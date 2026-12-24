"""Finds what an exception keeps that made-up arguments cannot stand for: a request, a node, a lock.

A value is "plain" if its type is known and pickles, "object" if something shows that it is not
plain, and "unknown" otherwise. What counts is an annotation, a default, how the class uses the
argument, and what the package's own code passes to it or sets on it.
"""

from __future__ import annotations

import ast
import collections.abc as abc
import dataclasses
import datetime
import enum
import inspect
import os
import pathlib
import re
import sys
import types
import typing

from ._build import _PLANS, StandIn, _attempt, _constructor, _guess, _hints
from ._check import state

PLAIN, OBJECT, UNKNOWN = "plain", "object", "unknown"
ARGS: dict = {}  # id of a class -> calls: (positional, by keyword), each (verdict, why)
OPEN: set = set()  # ids of classes that are also called with *args or **kwargs
SET: dict = {}  # id of a class -> {attribute: (verdict, why)}, set on it from outside

_BY_VALUE = (str, bytes, bytearray, int, float, complex, bool, type(None), range, slice, type)
_BY_VALUE += (enum.Enum, pathlib.PurePath, datetime.date, datetime.time, datetime.timedelta)
_BY_VALUE += (datetime.tzinfo, re.Pattern)
_CONTAINERS = (dict, list, tuple, set, frozenset, abc.Mapping, abc.Collection)
_ABSTRACT = (abc.Iterable, abc.Collection, abc.Sequence, abc.Container, abc.Sized, abc.Hashable)
_ABSTRACT += (os.PathLike,)
# Reading one of these from a value does not show that it is an object of its own.
_COMMON = set(dir(object)).union(
    *map(dir, (str, bytes, int, float, dict, list, tuple, set, type, len, OSError, pathlib.Path)),
    *map(dir, (datetime.datetime, SyntaxError, UnicodeDecodeError, enum.Enum, dir)),
    ("name", "value", "code", "message", "msg", "__traceback__", "__dict__"),
)
_PLAIN_CALLS = {
    "str", "repr", "int", "len", "float", "bool", "format", "ascii", "hex", "oct", "bin", "type",
    "round", "sum", "abs", "id", "hash", "chr", "ord", "bytes", "isinstance", "hasattr",
}  # fmt: skip
_PLAIN_METHODS = {
    "format", "join", "decode", "encode", "strip", "lstrip", "rstrip", "lower", "upper", "replace",
    "hex", "isoformat", "as_posix", "splitlines", "title", "total_seconds", "getvalue", "strftime",
    "__str__", "__repr__", "format_map", "capitalize", "count", "index", "startswith", "endswith",
}  # fmt: skip
_PLAIN_WORDS = set(
    "str int float bool bytes complex None Optional Union List Dict Tuple Set Sequence Iterable"
    " Mapping Literal Type type list dict tuple set frozenset FrozenSet typing t Path PurePath"
    " datetime date timedelta PathLike UUID Decimal MutableMapping Collection LiteralString Text".split()
)


class AnException(str):
    """The reason "an exception", with the classes it may be: the class, or its name if unresolved."""

    classes: tuple = ()
    where: str = ""

    def __new__(cls, classes=(), text="an exception"):
        self = super().__new__(cls, text)
        self.classes = tuple(classes)
        self.where = text[len("an exception") :]
        return self


def is_a(value, kinds) -> bool:
    """`isinstance` without asking the value for `__class__`, which runs code of a lazy object."""
    return issubclass(type(value), kinds)


def worst(verdicts):
    """object before unknown before plain. Of the unknown ones an exception comes first."""
    seen = [v for v in verdicts if v]
    if all(verdict[0] != OBJECT for verdict in seen):
        held = [v[1] for v in seen if v[0] == UNKNOWN and isinstance(v[1], AnException)]
        if held:
            return UNKNOWN, AnException(dict.fromkeys(c for h in held for c in h.classes), held[0])
    for wanted in (OBJECT, UNKNOWN):
        for verdict in seen:
            if verdict[0] == wanted:
                return verdict
    return seen[0] if seen else (UNKNOWN, "")


def by_type(tp, depth: int = 0) -> tuple:
    """The verdict for a value of this type."""
    if tp is None or tp is typing.Any or tp is object or isinstance(tp, typing.TypeVar):
        return (PLAIN, "") if tp is None else (UNKNOWN, "")
    if depth > 5:
        return UNKNOWN, ""
    if hasattr(tp, "__supertype__"):  # NewType
        return by_type(tp.__supertype__, depth + 1)
    if isinstance(tp, str):
        return by_text(tp)
    if isinstance(tp, typing.ForwardRef):
        return by_text(tp.__forward_arg__)
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if origin is typing.Literal:
        return PLAIN, ""
    if origin is typing.Annotated:
        return by_type(args[0], depth + 1)
    if origin is typing.Union or getattr(origin, "__name__", "") == "UnionType":
        return worst(by_type(arg, depth + 1) for arg in args)
    base = origin or tp
    if not isinstance(base, type):
        return UNKNOWN, ""
    if base is abc.Callable:
        return OBJECT, "a function"
    if issubclass(base, _BY_VALUE):
        return PLAIN, ""
    if issubclass(base, BaseException):
        return UNKNOWN, AnException([base])
    name = f"of type {base.__qualname__}"
    fields = _fields(base)
    if fields is not None:
        inner = worst([(PLAIN, ""), *(by_type(f, depth + 1) for f in fields)])
        return (OBJECT, name) if inner[0] == OBJECT else inner
    if issubclass(base, _CONTAINERS) or base in _ABSTRACT:
        return worst([(PLAIN, ""), *(by_type(a, depth + 1) for a in args if a is not ...)])
    for klass in base.__mro__:
        if klass is not object and {"__reduce__", "__reduce_ex__", "__getstate__"} & set(
            vars(klass)
        ):
            return PLAIN, ""  # its author has thought of pickle
    return OBJECT, name


def _fields(cls: type):
    """Types of the fields of a class that only holds data, or None."""
    names = getattr(cls, "_fields", None) if issubclass(cls, tuple) else None
    if dataclasses.is_dataclass(cls):
        names = [f.name for f in dataclasses.fields(cls)]
    elif isinstance(getattr(cls, "__attrs_attrs__", None), tuple):
        names = [f.name for f in cls.__attrs_attrs__]
    elif isinstance(getattr(cls, "__pydantic_fields__", None), dict):
        names = list(cls.__pydantic_fields__)
    elif issubclass(cls, dict) and hasattr(cls, "__total__"):
        names = list(cls.__annotations__)
    if names is None:
        return None
    try:
        hints = typing.get_type_hints(cls)
    except Exception:
        hints = {}
        for klass in reversed(cls.__mro__):
            hints.update(vars(klass).get("__annotations__") or {})
    return [hints.get(name, typing.Any) for name in names]


def by_text(text: str, module=None) -> tuple:
    """The verdict for an annotation as it is written, which may name what is not imported."""
    if module is not None:
        try:
            return by_type(eval(text, dict(vars(module))) if text != "None" else None)
        except Exception:
            pass
    bare = re.sub(r"Literal\[[^]]*\]|(['\"])(.*?)\1", r" \2 ", text)
    words = set(re.findall(r"[A-Za-z_][\w.]*", bare))
    words = {w.rpartition(".")[2] for w in words}
    if words <= _PLAIN_WORDS:
        return PLAIN, ""
    if words & {"Any", "object"} or not words:
        return UNKNOWN, ""
    named = sorted(words - _PLAIN_WORDS)
    if all(w.endswith(("Error", "Exception", "Warning")) for w in named):
        return UNKNOWN, AnException(named)
    if all(len(w) < 3 or w.isupper() for w in named):
        return UNKNOWN, ""
    return OBJECT, f"of type {named[0]}"


def by_value(value) -> tuple:
    if is_a(value, (*_BY_VALUE, types.FunctionType, types.BuiltinFunctionType)):
        return PLAIN, ""  # functions of a module are pickled by name
    if is_a(value, _CONTAINERS):
        return PLAIN, ""
    return by_type(type(value))


class Reader:
    """Judges an expression in the package's source by what surrounds it."""

    def __init__(self, module, resolve, around):
        self.module, self.resolve, self.around = module, resolve, around  # enclosing nodes
        inner = [n for n in around if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        self.function = inner[-1] if inner else None
        self.classes = [n for n in around if isinstance(n, ast.ClassDef)]

    def judge(self, node, depth: int = 0) -> tuple:
        found = self._judge(node, depth) if depth < 5 else (UNKNOWN, "")
        if found[0] == UNKNOWN and isinstance(node, (ast.Name, ast.Attribute)):
            read = self._used_as_object(node)
            if read:
                return OBJECT, f"an object, its .{read} is used"
        return found

    def _judge(self, node, depth) -> tuple:
        def sub(*nodes):
            return worst([self.judge(n, depth + 1) for n in nodes])

        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.Compare)):
            return PLAIN, ""
        if isinstance(node, ast.UnaryOp):
            return (PLAIN, "") if isinstance(node.op, ast.Not) else sub(node.operand)
        if isinstance(node, (ast.Lambda, ast.GeneratorExp)):
            return OBJECT, "a function" if isinstance(node, ast.Lambda) else "a generator"
        if isinstance(node, ast.BinOp):
            sides = [self.judge(n, depth + 1) for n in (node.left, node.right)]
            return (PLAIN, "") if (PLAIN, "") in sides else worst(sides)
        if isinstance(node, ast.BoolOp):
            return sub(*node.values)
        if isinstance(node, ast.IfExp):
            return sub(node.body, node.orelse)
        if isinstance(node, ast.NamedExpr):
            return sub(node.value)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return sub(*node.elts) if node.elts else (PLAIN, "")
        if isinstance(node, ast.Dict):
            return sub(*node.values) if node.values else (PLAIN, "")
        if isinstance(node, (ast.ListComp, ast.SetComp)):
            return sub(node.elt)
        if isinstance(node, ast.DictComp):
            return sub(node.value)
        if isinstance(node, ast.Call):
            return self._call(node, depth)
        if isinstance(node, ast.Name):
            return self._name(node, depth)
        if isinstance(node, ast.Attribute):
            if node.attr in ("__name__", "__qualname__", "__module__", "__doc__", "__class__"):
                return PLAIN, ""
            return self._attribute(node)
        return UNKNOWN, ""

    def _call(self, node, depth):
        func = node.func
        if isinstance(func, ast.Name) and not self._local(func.id):
            if func.id in _PLAIN_CALLS:
                return PLAIN, ""
            if func.id in ("sorted", "list", "tuple", "dict", "set", "frozenset", "vars"):
                return PLAIN, ""
        if isinstance(func, ast.Attribute) and func.attr in _PLAIN_METHODS:
            return PLAIN, ""
        if ast.unparse(func) in ("sys.exc_info", "inspect.currentframe", "sys._getframe"):
            return OBJECT, "a traceback or frame"
        target = self.resolve(func)
        if is_a(target, type):
            return by_type(target)
        if is_a(target, types.FunctionType) and not inspect.iscoroutinefunction(target):
            wanted = target.__annotations__.get("return", typing.Any)
            home = sys.modules.get(target.__module__)
            return by_text(wanted, home) if isinstance(wanted, str) else by_type(wanted)
        return UNKNOWN, ""

    def _local(self, name: str) -> list:
        """How the function binds the name: annotations, values or None for anything else."""
        if self.function is None:
            return []
        found = []
        spec = self.function.args
        for arg in (*spec.posonlyargs, *spec.args, *spec.kwonlyargs):
            if arg.arg == name:
                found.append(("annotation", arg.annotation, arg))
        if name in [a.arg for a in (spec.vararg, spec.kwarg) if a]:
            found.append((None, None, None))
        for node in ast.walk(self.function):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == name:
                        found.append(("value", node.value, None))
                    elif any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(target)):
                        if isinstance(target, (ast.Tuple, ast.List, ast.Starred)):
                            found.append((None, None, None))
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if node.target.id == name:
                    found.append(("annotation", node.annotation, None))
            elif isinstance(node, ast.NamedExpr) and node.target.id == name:
                found.append(("value", node.value, None))
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                if any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(node.target)):
                    found.append((None, None, None))
            elif isinstance(node, ast.withitem) and node.optional_vars is not None:
                if any(
                    isinstance(n, ast.Name) and n.id == name for n in ast.walk(node.optional_vars)
                ):
                    found.append((None, None, None))
            elif isinstance(node, ast.ExceptHandler) and node.name == name:
                found.append(("exception", node, None))
            elif (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node is not self.function
                and node.name == name
            ):
                found.append(("function", None, None))
        return found

    def _name(self, node, depth):
        bound = self._local(node.id)
        verdicts = []
        for kind, value, arg in bound:
            if kind == "annotation" and value is not None:
                verdicts.append(by_text(ast.unparse(value), self.module))
            elif kind == "annotation" and arg is not None and self._is_self(arg):
                verdicts.append((OBJECT, f"the {self.classes[-1].name} itself"))
            elif kind == "value" and node not in ast.walk(value):
                verdicts.append(self.judge(value, depth + 1))
            elif kind == "exception":
                caught = ()
                if any(inner is node for inner in ast.walk(value)):
                    caught = [self.resolve(n) for n in names_of(value.type)]
                    caught = [c for c in caught if is_a(c, type)]
                verdicts.append((UNKNOWN, AnException(caught)))
            elif kind == "function":
                verdicts.append((OBJECT, "a local function"))
            else:
                verdicts.append((UNKNOWN, ""))
        if bound:
            return worst(verdicts)
        value = vars(self.module).get(node.id, self)
        return (UNKNOWN, "") if value is self else by_value(value)

    def _is_self(self, arg) -> bool:
        spec = self.function.args
        first = [*spec.posonlyargs, *spec.args][:1]
        static = any(
            isinstance(d, ast.Name) and d.id in ("staticmethod", "classmethod")
            for d in self.function.decorator_list
        )
        return bool(self.classes and first and first[0] is arg and arg.arg == "self" and not static)

    def _attribute(self, node):
        """`self.name` by the annotations in the class that surrounds it."""
        if not (isinstance(node.value, ast.Name) and node.value.id == "self" and self.classes):
            return UNKNOWN, ""
        for item in ast.walk(self.classes[-1]):
            if isinstance(item, ast.AnnAssign):
                target = item.target
                mine = isinstance(target, ast.Name) and target.id == node.attr
                mine = mine or ast.dump(target).replace("Store", "Load") == ast.dump(node)
                if mine:
                    return by_text(ast.unparse(item.annotation), self.module)
        return UNKNOWN, ""

    def _used_as_object(self, node) -> str:
        """An attribute that is read from the same expression and that plain values do not have."""
        text = ast.unparse(node)
        inside = self.classes[-1] if text.startswith("self.") and self.classes else self.function
        for item in ast.walk(inside) if inside is not None else ():
            if isinstance(item, ast.Attribute) and item.attr not in _COMMON:
                if isinstance(item.value, type(node)) and ast.unparse(item.value) == text:
                    return item.attr
        return ""


class _Tracer(StandIn):
    """A stand-in that remembers what was read from it."""

    def __init__(self, name):
        super().__init__(name)
        self.__dict__["_read"] = []

    def __getattr__(self, name):
        if not name.startswith("__") and name not in _COMMON:
            self.__dict__["_read"].append(name)
        return super().__getattr__(name)


def _holds(value, wanted, depth: int = 0) -> bool:
    if value is wanted:
        return True
    if depth < 3 and type(value) in (list, tuple, set, frozenset):
        return any(_holds(v, wanted, depth + 1) for v in value)
    if depth < 3 and type(value) is dict:
        return any(_holds(v, wanted, depth + 1) for v in value.values())
    return False


def _trace(cls, func, params, hints, param):
    """(attributes that keep this argument, what was read from it), or None if it cannot be told."""
    optional = [param.name] if param.default is not param.empty else []
    for plan in _PLANS:
        tracer = _Tracer(param.name)
        try:
            exc = _attempt(cls, func, params, hints, plan, optional, {param.name: tracer})
        except Exception:
            continue
        kept = [name for name, value in state(exc).items() if _holds(value, tracer)]
        return kept, tracer.__dict__["_read"]
    return None


def _passed(cls, params) -> tuple:
    """Verdicts on what the package's own calls pass: by argument, and by name for **kwargs."""
    found: dict = {}
    loose: dict = {}
    signature = inspect.Signature(params)
    for args, kwargs in ARGS.get(id(cls), ()):
        try:
            bound = signature.bind(*args, **kwargs).arguments
        except TypeError:
            continue
        for name, value in bound.items():
            kind = signature.parameters[name].kind
            if kind is inspect.Parameter.VAR_POSITIONAL:
                value = worst(value)
            elif kind is inspect.Parameter.VAR_KEYWORD:
                for key, verdict in value.items():
                    loose.setdefault(key, []).append(verdict)
                continue
            found.setdefault(name, []).append(value)
    return found, loose


def _argument(param, hints, func, passed, read) -> tuple:
    """The verdict on one argument that the exception keeps."""
    written = param.annotation
    verdict = UNKNOWN, ""
    if param.name in hints:
        verdict = by_type(hints[param.name])
    elif isinstance(written, str):
        verdict = by_text(written, sys.modules.get(func.__module__))
    if verdict[0] == PLAIN:
        # `msg: str`, but the package raises it with another exception: the call is what happens.
        given = [v for v in passed or () if isinstance(v[1], AnException)]
        return worst(given) if given else verdict
    try:
        made = _guess(param, hints, "plain", ())
    except Exception:
        made = None
    if type(made).__module__.partition(".")[0] in ("httpx", "requests"):
        return PLAIN, ""  # a real one was tried
    if verdict[0] == OBJECT:
        return verdict
    calls = worst(passed) if passed else (UNKNOWN, "")
    if calls[0] == OBJECT:
        return calls
    if read:
        return OBJECT, f"an object, its .{read[0]} is used"
    if calls[0] == PLAIN:
        return calls
    if param.default is not param.empty and param.default is not None:
        return by_value(param.default)
    return worst([calls, verdict]) if calls[1] else verdict


def carried(cls: type) -> dict:
    """{attribute: (verdict, why)} of what the class keeps and that is not plain."""
    found: dict = {}

    def add(name, verdict):
        if verdict[0] != PLAIN:
            found[name] = worst([verdict, found.get(name)])

    def keep(argument, kept, verdict):
        if kept:
            own = [name for name in kept if name != "args"]
            for name in own or [f"args ({argument})"]:
                add(name, verdict)

    func, params = _constructor(cls)
    if params is None:
        params = []
    if func is None:  # everything it is called with stays in args
        for args, kwargs in ARGS.get(id(cls), ()):
            for verdict in args:
                if verdict[0] == OBJECT or isinstance(verdict[1], AnException):
                    add("args", verdict)
    hints = _hints(func) if func is not None else {}
    passed, loose = _passed(cls, params) if func is not None else ({}, {})
    calls = len(ARGS.get(id(cls), ())) if id(cls) not in OPEN else 0
    for param in params:
        if param.kind is param.VAR_KEYWORD:
            for name, verdicts in loose.items():
                if worst(verdicts)[0] == OBJECT or isinstance(worst(verdicts)[1], AnException):
                    given = inspect.Parameter(name, param.KEYWORD_ONLY)
                    traced = _trace(cls, func, params, hints, given)
                    keep(name, traced[0] if traced else (), worst(verdicts))
            continue
        if param.kind is param.VAR_POSITIONAL:
            verdict = worst(passed.get(param.name, ()))
            if verdict[0] == OBJECT or isinstance(verdict[1], AnException):
                add("args", verdict)
            continue
        traced = _trace(cls, func, params, hints, param)
        if traced is None or not traced[0]:
            continue
        kept, read = traced
        verdict = _argument(param, hints, func, passed.get(param.name), read)
        if (
            verdict[0] == OBJECT
            and calls
            and param.name not in passed
            and param.default is not param.empty
        ):
            verdict = UNKNOWN, f"{verdict[1]}, but the package's own calls leave it out"
        keep(param.name, kept, verdict)
    for klass in cls.__mro__:
        for name, verdict in SET.get(id(klass), {}).items():
            add(name, verdict)
    return found


def names_of(node) -> list:
    """The expressions that an `except` clause names."""
    if node is None:
        return []
    return list(node.elts) if isinstance(node, ast.Tuple) else [node]
