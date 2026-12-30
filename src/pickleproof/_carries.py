"""Finds what an exception keeps that made-up arguments cannot stand for: a request, a node, a lock.

A value is "plain" if its type is known and pickles, "object" if something shows that it is not
plain, and "unknown" otherwise. What counts is an annotation, a default, how the class uses the
argument, and what the package's own code passes to it or sets on it.
"""

from __future__ import annotations

import ast
import builtins
import collections.abc as abc
import copyreg
import dataclasses
import datetime
import dis
import enum
import functools
import inspect
import io
import itertools
import os
import pathlib
import re
import struct
import sys
import textwrap
import tokenize
import types
import typing

from ._build import _PLANS, StandIn, _attempt, _constructor, _guess, _hints
from ._check import state

PLAIN, OBJECT, UNKNOWN = "plain", "object", "unknown"
MISSING = object()  # a name that stands for nothing known
_TYPING: dict = {}  # id of a module -> what `_for_typing` found
_GONE: dict = {}  # id of a module -> names of a failed import, for which it has a None
_NAMES: dict = {}  # id of a module -> what its annotations can name
_FIELDS: dict = {}  # id of a class -> (the class, so that the id stays its own, what `_fields` found)
_STORED: dict = {}  # the same for what `_read_stored` found
_OUTSIDE: dict = {}  # id of a module -> (the module, what `_given_outside` found)
_ONLY: dict = {}  # id of a class -> (class, whether its values keep nothing beside their fields)
_INSIDE: dict = {}  # (id of a class that only holds data, depth) -> the verdict on its fields
ARGS: dict = {}  # id of a class -> calls: (positional, by keyword), each (verdict, why)
OPEN: set = set()  # ids of classes that are also called with *args or **kwargs
SET: dict = {}  # id of a class -> {attribute: (verdict, why)}, set on it from outside

_BY_VALUE = (str, bytes, bytearray, int, float, complex, bool, type(None), range, slice, type)
_BY_VALUE += (enum.Enum, pathlib.PurePath, datetime.date, datetime.time, datetime.timedelta)
_BY_VALUE += (datetime.tzinfo, re.Pattern)
_CONTAINERS = (dict, list, tuple, set, frozenset, abc.Mapping, abc.Collection)
_ABSTRACT = (abc.Iterable, abc.Collection, abc.Sequence, abc.Container, abc.Sized, abc.Hashable)
_ABSTRACT += (os.PathLike,)
_WAYS = {
    "__reduce_ex__",
    "__reduce__",
    "__getstate__",
}  # sorted backwards, pickle asks in this order
_SLOTS = (types.MemberDescriptorType, types.GetSetDescriptorType)
_LIBRARY = ("collections", "collections.abc", "typing")
_OPEN_FILES = (io.FileIO, io.TextIOWrapper, io.BufferedReader, io.BufferedWriter)
_OPEN_FILES += (io.BufferedRandom, io.BufferedRWPair)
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
# Seen in a call, these count more than an annotation that says the argument is plain.
_NEVER_PLAIN = ("a function", "a local function", "a generator", "a traceback or frame")


class AnException(str):
    """The reason "an exception", with the classes it may be: the class, or its name if unresolved."""

    classes: tuple = ()
    where: str = ""

    def __new__(cls, classes=(), text="an exception"):
        self = super().__new__(cls, text)
        self.classes = tuple(classes)
        self.where = text[len("an exception") :]
        return self


class Perhaps(str):
    """The reason of "object" for a value that may also be plain."""


def is_a(value, kinds) -> bool:
    """`isinstance` without asking the value for `__class__`, which runs code of a lazy object."""
    return issubclass(type(value), kinds)


def _key(name_or_class):
    """Stands for it in a comparison: a class may refuse to be compared or to be a key."""
    return name_or_class if is_a(name_or_class, str) else id(name_or_class)


def worst(verdicts):
    """object before unknown before plain. Of the unknown ones an exception comes first."""
    seen = [v for v in verdicts if v]
    if all(verdict[0] != OBJECT for verdict in seen):
        held = [v[1] for v in seen if v[0] == UNKNOWN and isinstance(v[1], AnException)]
        if held:
            classes = {_key(c): c for h in held for c in h.classes}
            return UNKNOWN, AnException(classes.values(), held[0])
    for wanted in (OBJECT, UNKNOWN):
        for verdict in seen:
            if verdict[0] == wanted:
                return verdict
    return seen[0] if seen else (UNKNOWN, "")


def member(owner, name: str):
    """What `owner.name` is, without running code of the package."""
    if is_a(owner, types.ModuleType):
        return vars(owner).get(name, MISSING)
    if is_a(owner, type):
        return next((vars(k)[name] for k in owner.__mro__ if name in vars(k)), MISSING)
    return MISSING


def _from(module, node) -> str:
    """The full name of the module after `from`."""
    package = getattr(module, "__package__", None) or ""
    base = package.rsplit(".", node.level - 1)[0] if node.level else ""
    return ".".join(filter(None, (base, node.module)))


def imported(module, node) -> dict:
    """What an import statement of this module binds, as far as it is loaded."""
    found = {}
    for alias in node.names:
        if isinstance(node, ast.ImportFrom):
            full = _from(module, node)
            value = member(sys.modules.get(full), alias.name)
            if value is MISSING:
                value = sys.modules.get(f"{full}.{alias.name}", MISSING)
            found[alias.asname or alias.name] = value
        else:
            name = alias.name if alias.asname else alias.name.partition(".")[0]
            found[alias.asname or name] = sys.modules.get(name, MISSING)
    return found


def _plain_by_source(full: str, name: str) -> bool:
    """Whether `from full import name` gives an enum, or a class of texts or numbers, by the source
    alone: the module is not loaded, for example because it needs a library that is not installed."""
    return bool(_by_source(full, name, {}))


def _by_source(full: str, name: str, seen: dict):
    """The same, or None if nothing in the module binds the name. All that binds it must say it."""
    if full in ("enum", "builtins"):
        known = member(sys.modules[full], name)
        if known is MISSING:
            return None
        return is_a(known, type) and issubclass(known, (enum.Enum, str, bytes, int, float))
    if (full, name) in seen:
        return seen[full, name]
    path, package = _file_of(full)
    if path is None or len(seen) > 200:
        return False
    seen[full, name] = None  # while it is being read, for modules that import each other
    found = []
    for node, original in _binding(path, name):
        if isinstance(node, ast.ImportFrom):
            base = package.rsplit(".", node.level - 1)[0] if node.level else ""
            source = ".".join(filter(None, (base, node.module)))
            said = _by_source(source, original or name, seen)
            if original or said is not None:
                found.append(bool(said))
        elif isinstance(node, ast.ClassDef):
            found.append(any(_plain_base(full, path, base, name, seen) for base in node.bases))
        else:
            found.append(False)
    seen[full, name] = all(found) if found else None
    return seen[full, name]


def _plain_base(full: str, path: str, base, name: str, seen: dict) -> bool:
    if isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name):
        bound = [node for node, _ in _binding(path, base.value.id)]
        if not bound or not all(isinstance(node, ast.Import) for node in bound):
            return False
        names = {(a.asname or a.name, a.name) for node in bound for a in node.names}
        meant = {module for alias, module in names if alias == base.value.id}
        return meant == {"enum"} and bool(_by_source("enum", base.attr, seen))
    if not isinstance(base, ast.Name) or base.id == name:
        return False
    said = _by_source(full, base.id, seen)
    return bool(_by_source("builtins", base.id, seen) if said is None else said)


def _binding(path: str, name: str) -> list:
    """The statements of a file that bind the name, or may do it with a `*`, each with the name that
    the thing has where it is imported from."""
    found = []
    todo = list(_parsed(path))
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.If, ast.Try, ast.ExceptHandler)):
            todo += ast.iter_child_nodes(node)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*" or (alias.asname or alias.name) == name:
                    found.append((node, None if alias.name == "*" else alias.name))
        elif {name, "*"} & _bound_in(node):
            found.append((node, None))
    return found


def _bound_in(node) -> set:
    """The names that a statement binds anywhere inside it."""
    found = set()
    for inner in ast.walk(node):
        if isinstance(inner, ast.Name) and not isinstance(inner.ctx, ast.Load):
            found.add(inner.id)
        elif isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(inner.name)
        elif isinstance(inner, (ast.Import, ast.ImportFrom)):
            found.update(alias.asname or alias.name.partition(".")[0] for alias in inner.names)
        elif isinstance(inner, ast.ExceptHandler) or type(inner).__name__ in (
            "MatchAs",
            "MatchStar",
        ):
            found.add(inner.name)
        elif type(inner).__name__ == "MatchMapping":
            found.add(inner.rest)
    return found


def _file_of(full: str) -> tuple:
    """(the .py file of a module, its package), found beside a parent that is loaded."""
    parent, rest = full, []
    while parent and not is_a(sys.modules.get(parent), types.ModuleType):
        parent, _, last = parent.rpartition(".")
        rest.insert(0, last)
    loaded = vars(sys.modules[parent]) if parent else {}
    if not rest:
        path = str(loaded.get("__file__"))
        return (path if path.endswith(".py") else None), str(loaded.get("__package__") or "")
    try:
        folders = [str(folder) for folder in loaded.get("__path__") or ()]
    except Exception:
        folders = []
    for folder in folders:
        path = os.path.join(folder, *rest)
        if os.path.isfile(os.path.join(path, "__init__.py")):
            return os.path.join(path, "__init__.py"), full
        if os.path.isfile(path + ".py"):
            return path + ".py", full.rpartition(".")[0]
    return None, ""


@functools.lru_cache(64)
def _parsed(path: str) -> list:
    """What stands in a file of the package, or nothing if it cannot be read."""
    try:
        if os.path.getsize(path) > 2_000_000:
            return []
        with tokenize.open(path) as file:
            return ast.parse(file.read()).body
    except (OSError, ValueError, SyntaxError, RecursionError, MemoryError):
        return []


def _for_typing(module) -> dict:
    """The names that the module imports under an `if` or a `try`, as far as they are loaded."""
    path = vars(module).get("__file__")
    if id(module) in _TYPING:
        return _TYPING[id(module)]
    found: dict = _TYPING.setdefault(id(module), {})
    try:
        if not str(path).endswith(".py") or os.path.getsize(path) > 2_000_000:
            return found
        with tokenize.open(path) as file:
            body = ast.parse(file.read()).body
    except (OSError, ValueError, SyntaxError, RecursionError, MemoryError):
        return found
    todo = [(node, False, False) for node in body]
    told: dict = {}  # what the type checker is told, which goes before the other imports
    tried, typed = set(), set()  # imported in a `try` and not there, bound for the type checker
    plain, other = set(), set()  # not loaded: an enum or the like by its source, or not known
    while todo:
        node, checker, trying = todo.pop()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for name, value in imported(module, node).items():
                if value is not MISSING and value is not None:
                    if not _makes(value):
                        (told if checker else found)[name] = value
                elif trying and _not_there(node):
                    tried.add(name)
                elif checker and value is MISSING and isinstance(node, ast.ImportFrom):
                    names = {alias.asname or alias.name: alias.name for alias in node.names}
                    is_plain = _plain_by_source(_from(module, node), names[name])
                    (plain if is_plain else other).add(name)
                if checker:
                    typed.add(name)
        elif isinstance(node, (ast.If, ast.Try, ast.ExceptHandler)):
            if isinstance(node, ast.If):
                words = {getattr(n, "attr", getattr(n, "id", "")) for n in ast.walk(node.test)}
                checker = checker or "TYPE_CHECKING" in words
            trying = trying or isinstance(node, ast.Try)
            todo += [(inner, checker, trying) for inner in ast.iter_child_nodes(node)]
        elif checker and isinstance(node, ast.ClassDef):
            typed.add(node.name)
            other.add(node.name)
        elif checker and isinstance(node, (ast.Assign, ast.AnnAssign)):
            if not (isinstance(node.value, ast.Constant) and node.value.value is None):
                typed.update(n.id for n in ast.walk(node) if isinstance(n, ast.Name))
                if node.value is None or ast.unparse(node.value) not in ("Any", "typing.Any"):
                    other.update(_bound_in(node))
    for name in plain - other - set(told):
        told[name] = enum.Enum  # stands for it: what counts is that it is plain
    found.update(told)
    _GONE[id(module)] = tried - typed
    return found


def _makes(value) -> bool:
    """Whether an annotation names a function, as `Lock` of threading is before Python 3.13."""
    kinds = (types.FunctionType, types.BuiltinFunctionType, types.MethodType)
    return is_a(value, kinds) and not hasattr(value, "__supertype__")


def _makes_inside(tp, depth: int = 0, seen=None) -> bool:
    """Whether a type names a function or a class that holds more than it shows, also as a field."""
    base = typing.get_origin(tp) or tp
    if _makes(tp) or _holds_more(base):
        return True
    seen = set() if seen is None else seen
    parts = typing.get_args(tp) if depth < 8 and typing.get_origin(tp) is not typing.Literal else ()
    if hasattr(tp, "__metadata__"):
        parts = parts[:1]  # the rest of Annotated is not about the type
    if depth < 8 and is_a(base, type) and id(base) not in seen:
        seen.add(id(base))  # a class can have itself as a field
        home = sys.modules.get(base.__module__) if is_a(base.__module__, str) else None
        parts = (*parts, *(_meant(field, home) for field in _fields_of(base) or ()))
    return any(_makes_inside(part, depth + 1, seen) for part in parts)


def _meant(tp, module):
    """What a field names, if it is still text."""
    if is_a(tp, str):
        try:
            return eval(tp, _names(module))
        except Exception:
            pass
    return tp


def _holds_more(cls) -> bool:
    """Whether a class only has the methods of a container, as the Request of starlette, which is a
    mapping and keeps much more than its keys."""
    if not is_a(cls, type) or not issubclass(cls, _CONTAINERS) or issubclass(cls, _BY_VALUE):
        return False
    if issubclass(cls, (dict, list, tuple, set, frozenset)) or cls.__module__ in _LIBRARY:
        return False
    return not any(_WAYS & set(vars(k)) for k in cls.__mro__ if k is not object)


def _not_there(node) -> bool:
    """Whether nothing of the package that is imported is loaded, so that it is not installed."""
    if isinstance(node, ast.ImportFrom):
        tops = {(node.module or "").partition(".")[0]} if not node.level else {"sys"}
    else:
        tops = {alias.name.partition(".")[0] for alias in node.names}
    return not tops & {"_typeshed", *sys.modules}  # that one is only for the type checker


def _names_types(value) -> bool:
    """Whether it is a class or made by `typing`, not any object of the program."""
    return is_a(value, (type, str)) or type(value).__module__ in ("types", "typing")


def _names(module) -> dict:
    """What the annotations of a module can name."""
    if not is_a(module, types.ModuleType):
        return {}
    if id(module) not in _NAMES:
        told = _for_typing(module)
        gone = _GONE.get(id(module), ())
        # What the program works with comes first. `Node = None` is a stopgap that says nothing
        # about the type, unless the import it stands for failed: then nobody can pass a Node.
        # `Node = "Node"` says nothing either, nor does a stand-in or a module named like the class.
        real = {
            k: v
            for k, v in vars(module).items()
            if (v is not None or k in gone)
            and not (type(v) is str and v == k)
            and (not is_a(told.get(k), type) or _names_types(v))
        }
        _NAMES[id(module)] = {**told, **real}
    return _NAMES[id(module)]


def by_type(tp, depth: int = 0, module=None) -> tuple:
    """The verdict for a value of this type. The module is where names in quotes belong."""
    if tp is None or tp is typing.Any or tp is object or isinstance(tp, typing.TypeVar):
        return (PLAIN, "") if tp is None else (UNKNOWN, "")
    if depth > 8:
        return UNKNOWN, ""
    if hasattr(tp, "__supertype__"):  # NewType
        return by_type(tp.__supertype__, depth + 1, module)
    if isinstance(tp, str):
        return by_text(tp, module, depth)
    if isinstance(tp, typing.ForwardRef):
        return by_text(tp.__forward_arg__, module, depth)
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if origin is typing.Literal:
        return PLAIN, ""
    if origin is typing.Annotated:
        return by_type(args[0], depth + 1, module)
    if origin is typing.Union or getattr(origin, "__name__", "") == "UnionType":
        parts = [by_type(arg, depth + 1, module) for arg in args]
        found = worst(parts)
        if found[0] == OBJECT and any(verdict[0] == PLAIN for verdict in parts):
            return OBJECT, Perhaps(found[1])
        return found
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
    fields = _fields_of(base)
    if fields is not None:
        home = sys.modules.get(base.__module__)
        if (id(base), depth) not in _INSIDE:
            inner = worst([(PLAIN, ""), *(by_type(f, depth + 1, home) for f in fields)])
            _INSIDE[id(base), depth] = inner
        inner = _INSIDE[id(base), depth]
        return (OBJECT, name) if inner[0] == OBJECT else inner
    holds = issubclass(base, _CONTAINERS) and not _sealed(base)
    if holds or any(base is a for a in _ABSTRACT):
        return worst([(PLAIN, ""), *(by_type(a, depth + 1, module) for a in args if a is not ...)])
    for klass in base.__mro__:
        if klass is not object and _WAYS & set(vars(klass)):
            if not _refuses(klass):
                return PLAIN, ""  # its author has thought of pickle
            return OBJECT, name
    stored = _stored(base)
    if stored is not None:
        if (id(base), depth) not in _INSIDE:
            home = sys.modules.get(base.__module__)
            inner = worst([(PLAIN, ""), *(by_type(f, depth + 1, home) for f in stored)])
            _INSIDE[id(base), depth] = inner
        if _INSIDE[id(base), depth][0] == PLAIN:
            return PLAIN, ""
    return OBJECT, name


def _sealed(cls: type) -> bool:
    """Whether pickle cannot send it although it may have the methods of a container: its way for
    pickle raises, or it has none and is written in C, as an element of lxml."""
    way = next((k for k in cls.__mro__ if k is not object and _WAYS & set(vars(k))), None)
    if way or issubclass(cls, (dict, list, tuple, set, frozenset)):
        return way is not None and _refuses(way)
    # What pickle asks too: is there room for more than __dict__, __weakref__ and the slots?
    places = (cls.__dictoffset__ > 0) + (cls.__weakrefoffset__ > 0)
    places += len(copyreg._slotnames(cls) or ())
    room = object.__basicsize__ + places * struct.calcsize("P")
    return cls.__itemsize__ != 0 or cls.__basicsize__ > room


def _refuses(cls: type) -> bool:
    """Whether what a class does when it is pickled is to raise, as a socket or an open file."""
    if any(cls is kind for kind in _OPEN_FILES):
        return True
    way = next(vars(cls)[name] for name in sorted(_WAYS, reverse=True) if name in vars(cls))
    homes = [str(getattr(k, "__module__", "")) for k in cls.__mro__]
    if getattr(way, "__name__", "") == "__reduce_cython__":
        # Cython gives every class this method. It works when this function stands beside it.
        module = sys.modules.get(homes[0])
        return module is not None and f"__pyx_unpickle_{cls.__name__}" not in vars(module)
    if homes[0].partition(".")[0] == "multidict" and cls.__name__.endswith("DictProxy"):
        return True  # the headers of aiohttp, in C
    if not is_a(way, types.FunctionType):
        return False
    if any(re.fullmatch(r"multiprocess(ing)?\.(pool|queues|synchronize)", h) for h in homes):
        return True  # what multiprocessing sends only while it starts a process
    if "assert_spawning" in way.__code__.co_names:
        return True  # the same: Value and Array, and the copies of billiard
    if "NotImplementedError" in way.__code__.co_names:
        return False  # the last is for the classes below it to write
    for step in dis.get_instructions(way):
        if step.opname == "RAISE_VARARGS":
            return True
        if "JUMP" in step.opname or step.opname.startswith(("RETURN", "YIELD", "FOR_", "SETUP")):
            return False
    return False


def _fields_of(cls: type):
    if id(cls) not in _FIELDS:  # not every class can be a key
        _FIELDS[id(cls)] = cls, _fields(cls)
    return _FIELDS[id(cls)][1]


def _field_names(cls: type):
    """Names of the fields of a class that only holds data, or None."""
    names = getattr(cls, "_fields", None) if issubclass(cls, tuple) else None
    if dataclasses.is_dataclass(cls):
        names = [f.name for f in dataclasses.fields(cls)]
    elif isinstance(getattr(cls, "__attrs_attrs__", None), tuple):
        names = [f.name for f in cls.__attrs_attrs__]
    elif isinstance(getattr(cls, "__pydantic_fields__", None), dict):
        names = list(cls.__pydantic_fields__)
    elif issubclass(cls, dict) and hasattr(cls, "__total__"):
        names = list(cls.__annotations__)
    return names


def _fields(cls: type):
    """Types of the fields of a class that only holds data, or None."""
    names = _field_names(cls)
    if names is None:
        return None
    hints = _hinted(cls)
    return [hints.get(name, typing.Any) for name in names]


def _hinted(cls: type) -> dict:
    try:
        return typing.get_type_hints(cls)
    except Exception:
        hints = {}
        for klass in reversed(cls.__mro__):
            hints.update(vars(klass).get("__annotations__") or {})
        return hints


def _stored(cls: type):
    """Annotations of all that an ordinary class keeps, or None if it may keep anything else.

    Only a class whose `__init__` does nothing but store its arguments and constants, and whose
    other methods set nothing.
    """
    if id(cls) not in _STORED:
        _STORED[id(cls)] = cls, None  # for a class that leads back to itself
        try:
            _STORED[id(cls)] = cls, _read_stored(cls)
        except Exception:
            pass  # what cannot be read is not known to be plain
    return _STORED[id(cls)][1]


# Whose classes set attributes in ways of their own, which are known.
_MAKERS = {"builtins", "typing", "abc", "collections", "enum", "pydantic", "pydantic_core"}
_MAKERS |= {"attr", "attrs", "dataclasses"}
_ONCE = re.compile(r"\b(Async)?(Iterable|Iterator|Generator)\b")  # it may be a generator
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_TAKES_OVER = {"__new__", "__setattr__", "__getattr__", "__getattribute__"}


def _read_stored(cls: type):
    own = vars(cls)
    init = own.get("__init__")
    if type(cls) is not type or cls.__mro__ != (cls, object) or "<locals>" in cls.__qualname__:
        return None
    if not is_a(init, types.FunctionType) or _adds(cls, {"__init__"}) or _more_elsewhere(cls):
        return None
    try:
        body = ast.parse(textwrap.dedent(inspect.getsource(init))).body
    except Exception:
        return None
    if len(body) != 1 or not isinstance(body[0], ast.FunctionDef) or body[0].decorator_list:
        return None
    spec = body[0].args
    if not (spec.posonlyargs + spec.args):
        return None
    me, *params = [arg.arg for arg in (*spec.posonlyargs, *spec.args, *spec.kwonlyargs)]
    hints, fields, home = _written(init), _written(cls), sys.modules.get(cls.__module__)
    kept = [hint for hint in fields.values() if "ClassVar" not in str(hint)]
    steps = body[0].body
    if ast.get_docstring(body[0]) is not None:
        steps = steps[1:]
    for step in steps:
        targets = [step.target] if isinstance(step, ast.AnnAssign) else getattr(step, "targets", ())
        if not isinstance(step, (ast.Assign, ast.AnnAssign)) or not all(
            isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == me
            for t in targets
        ):
            return None
        told = [fields[t.attr] for t in targets if t.attr in fields]
        if isinstance(step, ast.AnnAssign):
            told.append(ast.unparse(step.annotation))
        kept += told
        if isinstance(step.value, ast.Constant):
            if step.value.value is None and not told:
                return None  # filled in later, nobody says with what
            continue
        name = step.value.id if isinstance(step.value, ast.Name) else ""
        if name not in params or name not in hints:
            return None
        kept.append(hints[name])
    if not all(_only_fields(hint, home, {id(cls): cls}) for hint in kept):
        return None
    return kept


def _adds(cls: type, known=(), fields=()) -> bool:
    """Whether the body of a class has anything that may keep more than its fields, but for the
    names `known`."""
    for name, value in vars(cls).items():
        parts = [value]
        if is_a(value, property):
            parts = [value.fget, value.fset, value.fdel]
        elif is_a(value, (classmethod, staticmethod)):
            parts = [value.__func__]
        if name in known or all(_is_made(part) for part in parts):
            continue
        if name in _TAKES_OVER:
            return True
        if value is None and not name.startswith("__"):
            return True  # filled in later
        for part in parts:
            if is_a(part, types.FunctionType):
                if _may_set(part, fields):
                    return True
            elif name.startswith("__") or is_a(part, _SLOTS):
                continue
            elif hasattr(type(part), "__get__"):
                return True  # a cached_property or another descriptor, which may keep something
    return False


def _is_made(part) -> bool:
    """Whether it is a method that dataclasses, attrs or a named tuple wrote for the class."""
    if not is_a(part, types.FunctionType) or "__wrapped__" in vars(part):
        return False
    home = str(part.__globals__.get("__name__")).partition(".")[0]
    return part.__code__.co_filename.startswith("<") or home in _MAKERS


def _more_elsewhere(cls: type, seen=None) -> bool:
    """Whether a class below it keeps more, or a function beside it gives its values more."""
    seen = {} if seen is None else seen
    for sub in type.__subclasses__(cls):
        if str(sub.__module__).partition(".")[0] == __name__.partition(".")[0]:
            continue  # a stand-in of ours
        own, home = _written(sub), sys.modules.get(sub.__module__)
        for hint in own.values():
            if "ClassVar" in str(hint):
                continue
            if by_type(hint, module=home)[0] != PLAIN or not _only_fields(hint, home, seen):
                return True
        if _adds(sub, own, {*own, *(_field_names(sub) or ())}) or _more_elsewhere(sub, seen):
            return True
    return _given_outside(sys.modules.get(cls.__module__))


def _given_outside(module) -> bool:
    """Whether a module sets an attribute that no class in it has: `job.thread = Thread()`."""
    if id(module) not in _OUTSIDE:
        try:
            tree = ast.parse(inspect.getsource(module))
        except Exception:
            tree = ast.Module([], [])
        nodes = list(ast.walk(tree))
        inside = [n for n in nodes if isinstance(n, (*_FUNCTIONS, ast.ClassDef))]
        # `logger.propagate`, `wrapper.calls`: of the module or of a function, not of a value.
        methods = {id(n) for top in inside if isinstance(top, ast.ClassDef) for n in top.body}
        shared = {n.name for n in inside if id(n) not in methods}
        shared |= set(vars(module) if module else ())
        simple = {id(t) for n in nodes if isinstance(n, ast.Assign) for t in _literal_targets(n)}
        own, given = set(), set()
        for node in {n for top in inside for n in ast.walk(top)}:
            if isinstance(node, ast.ClassDef):
                fields = [s.target for s in node.body if isinstance(s, ast.AnnAssign)]
                own |= {t.id for t in fields if isinstance(t, ast.Name)}
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
                owner = node.value.id if isinstance(node.value, ast.Name) else ""
                if owner in ("self", "cls"):
                    own.add(node.attr)
                elif owner not in shared and id(node) not in simple:
                    given.add(node.attr)
        _OUTSIDE[id(module)] = module, any(not n.startswith("__") for n in given - own)
    return _OUTSIDE[id(module)][1]


def _literal_targets(node) -> list:
    """What an assignment sets, if it sets only numbers, texts and the like."""
    try:
        ast.literal_eval(node.value)
    except Exception:
        return []
    return node.targets


def _only_fields(tp, module=None, seen=None) -> bool:
    """Whether values of a type that is plain by its fields or contents keep nothing beside them,
    and the values in them neither."""
    seen, first = ({}, True) if seen is None else (seen, False)
    found = _only_parts(tp, module, seen)
    if first and found:
        _ONLY.update({key: (cls, True) for key, cls in seen.items()})
    return found


def _only_parts(tp, module, seen: dict) -> bool:
    tp = _meant(getattr(tp, "__forward_arg__", tp), module)
    tp = getattr(tp, "__supertype__", tp)  # NewType
    if is_a(tp, str):
        return not _ONCE.search(tp)  # plain by its words
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if tp is None or origin is typing.Literal:
        return True
    if hasattr(tp, "__metadata__"):
        args = args[:1]  # the rest of Annotated is not about the type
    if not all(_only_fields(arg, module, seen) for arg in args if arg is not ...):
        return False
    if origin in (typing.Union, typing.Annotated) or type(tp).__name__ == "UnionType":
        return True
    tp = origin or tp
    if hasattr(tp, "__metadata__") or not is_a(tp, type) or issubclass(tp, _BY_VALUE):
        return True
    if tp in (abc.Iterable, abc.Iterator, abc.Generator):
        return False
    if id(tp) in _ONLY:
        return _ONLY[id(tp)][1]
    if id(tp) in seen:
        return True  # for now: it leads back to itself
    seen[id(tp)] = tp
    found = _only_own(tp, seen)
    if not found:
        _ONLY[id(tp)] = tp, False
    return found


def _only_own(tp: type, seen: dict) -> bool:
    """The same for a class, by its fields, its methods and the classes below it."""
    stored, names = _stored(tp), _field_names(tp) or ()
    home = sys.modules.get(tp.__module__)
    if not all(_only_fields(f, home, seen) for f in stored or _fields_of(tp) or ()):
        return False
    if stored is not None:
        return True
    if getattr(tp, "__private_attributes__", None):
        return False  # of pydantic
    mine = [k for k in tp.__mro__ if str(k.__module__).partition(".")[0] not in _MAKERS]
    ways = [vars(k)[way] for k in mine if k is not object for way in _WAYS & set(vars(k))]
    if not all(_is_made(way) for way in ways):
        return True  # its author has thought of pickle
    if any(_adds(k, {*_written(k), *names}, names) for k in mine):
        return False
    for klass in mine:  # `class Rows(List[Row])`
        for arg in [a for b in vars(klass).get("__orig_bases__", ()) for a in typing.get_args(b)]:
            if isinstance(arg, typing.TypeVar) or arg is ...:
                continue
            if by_type(arg, module=home)[0] != PLAIN or not _only_fields(arg, home, seen):
                return False
    return not mine or not _more_elsewhere(tp, seen)


def _may_set(func, fields=()) -> bool:
    """Whether a method may set an attribute that is no field: it does, or a decorator hides what it does."""
    for _ in range(20):
        if _sets(func.__code__, fields):
            return True
        inner = vars(func).get("__wrapped__")
        if not is_a(inner, types.FunctionType):
            break
        func = inner
    # A method that is written in a class body knows no name from around it but those of Python.
    return any(not name.startswith("__") for name in func.__code__.co_freevars)


def _sets(code, fields=()) -> bool:
    """Whether a function sets an attribute that is no field, of anything, also in a function inside it."""
    if {"setattr", "__setattr__", "__dict__", "vars"} & set(code.co_names):
        return True
    steps = dis.get_instructions(code)
    if any(step.opname == "STORE_ATTR" and step.argval not in fields for step in steps):
        return True
    return any(_sets(inner, fields) for inner in code.co_consts if is_a(inner, types.CodeType))


def by_text(text: str, module=None, depth: int = 0) -> tuple:
    """The verdict for an annotation as it is written, which may name what is not imported."""
    names = _names(module)
    bare = re.sub(r"Literal\[[^]]*\]|(['\"])(.*?)\1", r" \2 ", text)
    words = set(re.findall(r"[A-Za-z_][\w.]*", bare))
    if names:
        try:
            meant = eval(text, names) if text != "None" else None
            here, firsts = vars(module), {w.partition(".")[0] for w in words}
            told = any(w in names and names[w] is not here.get(w) for w in firsts)
            if told and _makes_inside(meant):
                raise TypeError("a function is no type")  # its name says more
            # Only a name for another text counts as a step, as it may lead back to itself.
            return by_type(meant, depth + isinstance(meant, str), module)
        except Exception:
            pass
    last = {w.rpartition(".")[2] for w in words}
    if last <= _PLAIN_WORDS:
        return PLAIN, ""
    if last & {"Any", "object"} or not last:
        return UNKNOWN, ""
    named = [w for w in sorted(words) if w.rpartition(".")[2] not in _PLAIN_WORDS]
    return worst(_by_word(word, names, depth) for word in named)


def _by_word(word: str, names: dict, depth: int) -> tuple:
    """The verdict for one name of an annotation that cannot be evaluated as a whole."""
    first, *rest = word.split(".")
    value = names.get(first, vars(builtins).get(first, MISSING))
    for part in rest:
        value = member(value, part)
    if value is not MISSING and not _makes_inside(value):
        return by_type(value, depth + 1)
    name = word.rpartition(".")[2]
    if name.endswith(("Error", "Exception", "Warning")):
        return UNKNOWN, AnException([name])
    if len(name) < 3 or name.isupper():
        return UNKNOWN, ""
    return OBJECT, f"of type {name}"


def by_value(value) -> tuple:
    if is_a(value, (*_BY_VALUE, types.FunctionType, types.BuiltinFunctionType)):
        return PLAIN, ""  # functions of a module are pickled by name
    if is_a(value, _CONTAINERS):
        return PLAIN, ""
    return by_type(type(value))


def _both(known, settled) -> tuple:
    """The verdict on an exception of which two things are known: of each pair of related classes
    the narrower one stays, and a class that is known by its name alone stays too."""
    if known is None or not isinstance(known[1], AnException):
        return settled
    left = []
    for one in known[1].classes:
        if not is_a(one, type):
            left.append(one)
            continue
        for other in settled[1].classes:
            # by their bases: `issubclass` may run code of the package
            if any(base is other for base in type.mro(one)):
                left.append(one)
            elif any(base is one for base in type.mro(other)):
                left.append(other)
    return (UNKNOWN, AnException(left)) if left else settled


class Reader:
    """Judges an expression in the package's source by what surrounds it."""

    def __init__(self, module, resolve, around):
        self.module, self.resolve, self.around = module, resolve, around  # enclosing nodes
        inner = [n for n in around if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        self.function = inner[-1] if inner else None
        self.classes = [n for n in around if isinstance(n, ast.ClassDef)]

    def judge(self, node, depth: int = 0) -> tuple:
        settled = self._settled(node) if isinstance(node, ast.Name) else None
        if settled is not None:
            if settled[0] == PLAIN or depth >= 5:
                return settled
            return _both(self._judge(node, depth), settled)
        found = self._judge(node, depth) if depth < 5 else (UNKNOWN, "")
        if found[0] == UNKNOWN and isinstance(node, (ast.Name, ast.Attribute)):
            read = self._used_as_object(node)
            if read:
                meant = self._meaning(node)
                if meant is not None and by_type(meant[0], module=meant[1])[0] == PLAIN:
                    try:
                        if all(_has(meant[0], name) for name in read) and _only_fields(*meant):
                            return PLAIN, ""
                    except Exception:
                        pass  # what cannot be read is not known to be plain
                return OBJECT, f"an object, its .{read[0]} is used"
        return found

    def _settled(self, node):
        """The verdict of an `if isinstance(name, ...)` around this use, or None if there is none
        that says enough: only that it is an exception, or a plain value, is taken from it."""
        found = None
        steps = list(ast.walk(self.function)) if self.function is not None else []
        for step in steps:
            if isinstance(step, (ast.Nonlocal, ast.Global)) and node.id in step.names:
                return None  # another function may bind it at any time
            if isinstance(step, ast.Lambda) and any(inner is node for inner in ast.walk(step)):
                return None  # it runs later, or the name is its own
        for step in steps:
            if not isinstance(step, ast.If):
                continue
            if not any(inner is node for item in step.body for inner in ast.walk(item)):
                continue
            if any(node.id in _bound_in(part) for part in (step.test, *step.body)):
                found = None  # it may be another value by now
                continue
            both = isinstance(step.test, ast.BoolOp) and isinstance(step.test.op, ast.And)
            for test in step.test.values if both else [step.test]:
                if not (isinstance(test, ast.Call) and len(test.args) == 2):
                    continue
                value, wanted = test.args
                if self._builtin(test.func) is not isinstance:
                    continue
                if not isinstance(value, ast.Name) or value.id != node.id:
                    continue
                named = wanted.elts if isinstance(wanted, ast.Tuple) else [wanted]
                classes = [self._builtin(n) for n in named]
                if not classes or not all(is_a(c, type) for c in classes):
                    continue
                if all(issubclass(c, BaseException) for c in classes):
                    found = _both(found, (UNKNOWN, AnException(classes)))
                elif all(issubclass(c, _BY_VALUE) for c in classes):
                    found = PLAIN, ""
        return found

    def _builtin(self, node):
        """What a name stands for, also if it is one of Python itself."""
        found = self.resolve(node)
        if found is MISSING and isinstance(node, ast.Name):
            if node.id not in vars(self.module) and not self._local(node.id):
                return vars(builtins).get(node.id, MISSING)
        return found

    def _meaning(self, node, depth: int = 0):
        """The type of an expression by the annotations it goes through, with the module that they
        are written in, or None if one is missing or the name is bound more than once."""
        if depth > 8:
            return None
        if isinstance(node, ast.Await) and isinstance(node.value, ast.Call):
            return self._returned(node.value, True, depth)
        if isinstance(node, ast.Call):
            return self._returned(node, False, depth)
        if isinstance(node, ast.Name):
            bound = self._local(node.id)
            if len(bound) != 1 or self.function is None:
                return None
            kind, value, _ = bound[0]
            if kind == "value":
                return self._meaning(value, depth + 1)
            return _told(value, self.module) if kind == "annotation" else None
        if not isinstance(node, ast.Attribute):
            return None
        if isinstance(node.value, ast.Name) and node.value.id == "self" and self.classes:
            return self._own_field(node.attr)
        owner = _only_class(self._meaning(node.value, depth + 1))
        if owner is None:
            return None
        for klass in owner.__mro__:
            if node.attr in _written(klass):
                home = sys.modules.get(klass.__module__)
                return _told(_hinted(owner).get(node.attr), home)
            if node.attr in vars(klass):
                got = vars(klass)[node.attr]
                return _gives(got.fget) if type(got) is property else None
        return None

    def _own_field(self, name: str):
        """The annotation of `self.name`, or that of the argument that `__init__` stores there."""
        written, stored = [], []
        for item in self.classes[-1].body:
            if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                if item.target.id == name:
                    written.append(item.annotation)
            if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            spec = item.args
            params = {a.arg: a for a in (*spec.posonlyargs, *spec.args, *spec.kwonlyargs)}
            for step in ast.walk(item):
                if isinstance(step, ast.Name) and not isinstance(step.ctx, ast.Load):
                    params.pop(step.id, None)  # no longer what was passed
            for step in ast.walk(item):
                if isinstance(step, ast.AnnAssign) and _is_own(step.target, name):
                    written.append(step.annotation)
                elif _is_own(step, name) and not isinstance(step.ctx, ast.Load):
                    stored.append(None)
                elif isinstance(step, ast.Assign) and item.name == "__init__":
                    given = params.get(step.value.id) if isinstance(step.value, ast.Name) else None
                    if given and len(step.targets) == 1 and _is_own(step.targets[0], name):
                        stored.append(given.annotation)
        if written:
            return _told(written[0], self.module) if len(written) == 1 else None
        # It is stored once, and there the argument has an annotation.
        given = [annotation for annotation in stored if annotation is not None]
        return _told(given[0], self.module) if len(stored) == 2 and len(given) == 1 else None

    def _returned(self, call, awaited: bool, depth: int):
        """What a call gives by the annotation of the function or method that is called."""
        func, target = call.func, self.resolve(call.func)
        bound = False
        if target is MISSING and isinstance(func, ast.Attribute):
            owner = _only_class(self._meaning(func.value, depth + 1))
            target, bound = member(owner, func.attr), True
            if is_a(target, (staticmethod, classmethod)):
                target, bound = target.__func__, is_a(target, classmethod)
        if is_a(target, type):
            return None if awaited else (target, None)
        if not is_a(target, types.FunctionType):
            return None
        if inspect.iscoroutinefunction(target) is not awaited:
            return None
        found = _gives(target)
        if found is None or not isinstance(found[0], typing.TypeVar):
            return found
        # `def load(model: type[T], ...) -> T` gives what is passed for the model.
        params = list(inspect.signature(target).parameters)[int(bound) :]
        given = {**dict(zip(params, call.args)), **{k.arg: k.value for k in call.keywords}}
        if any(isinstance(a, ast.Starred) for a in call.args):
            return None
        for name, value in given.items():
            wanted = _told(_written(target).get(name), found[1])
            if wanted and typing.get_origin(wanted[0]) is type:
                if typing.get_args(wanted[0]) == (found[0],):
                    made = self.resolve(value)
                    return (made, None) if is_a(made, type) else None
        return None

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
        if target is typing.cast and len(node.args) == 2:
            wanted, value = node.args
            quoted = isinstance(wanted, ast.Constant) and isinstance(wanted.value, str)
            found = by_text(wanted.value if quoted else ast.unparse(wanted), self.module)
            return self.judge(value, depth + 1) if found[0] == UNKNOWN else found
        if is_a(target, type):
            return by_type(target)
        if is_a(target, types.FunctionType) and not inspect.iscoroutinefunction(target):
            wanted = _written(target).get("return", typing.Any)
            home = sys.modules.get(target.__module__)
            return by_type(wanted, module=home)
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
            elif type(node).__name__ in ("MatchAs", "MatchStar", "MatchMapping"):
                if name in (getattr(node, "name", None), getattr(node, "rest", None)):
                    found.append((None, None, None))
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
            found = worst(verdicts)
            if any(verdict[0] != found[0] == OBJECT for verdict in verdicts):
                return OBJECT, Perhaps(found[1])  # which one it is here is not known
            return found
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

    def _used_as_object(self, node) -> list:
        """What is read from the same expression and is no attribute of plain values."""
        text = ast.unparse(node)
        inside = self.classes[-1] if text.startswith("self.") and self.classes else self.function
        read = []
        for item in ast.walk(inside) if inside is not None else ():
            if isinstance(item, ast.Attribute) and item.attr not in _COMMON:
                if isinstance(item.value, type(node)) and ast.unparse(item.value) == text:
                    read.append(item.attr)
        return read


def _has(tp, name: str) -> bool:
    """Whether values of the type have the attribute. If not, the annotation is not the truth."""
    if typing.get_origin(tp) is typing.Union or type(tp).__name__ == "UnionType":
        return all(_has(part, name) for part in typing.get_args(tp) if part is not type(None))
    tp = typing.get_origin(tp) or tp
    if not is_a(tp, type):
        return False
    if member(tp, name) is not MISSING or any(name in _written(k) for k in tp.__mro__):
        return True
    inits = [vars(k).get("__init__") for k in tp.__mro__]
    return any(is_a(f, types.FunctionType) and name in f.__code__.co_names for f in inits)


def _told(annotation, module):
    """An annotation as a type with its module, or None if it says nothing that can be named."""
    if isinstance(annotation, ast.AST):
        annotation = ast.unparse(annotation)
    for _ in range(2):  # it may be in quotes
        annotation = _meant(annotation, module)
    return None if annotation is None or is_a(annotation, str) else (annotation, module)


def _gives(func):
    """What a function says it returns, or None. A generator says it too, but gives a generator."""
    if not is_a(func, types.FunctionType):
        return None
    inner = func
    for _ in range(20):
        if inner.__code__.co_flags & (inspect.CO_GENERATOR | inspect.CO_ASYNC_GENERATOR):
            return None
        inner = vars(inner).get("__wrapped__")
        if not is_a(inner, types.FunctionType):
            break
    return _told(_written(func).get("return"), sys.modules.get(func.__module__))


def _only_class(meant):
    """The class of a value from which an attribute is read, so that it is not None there."""
    if meant is None:
        return None
    tp = meant[0]
    parts = [tp]
    if typing.get_origin(tp) is typing.Union or type(tp).__name__ == "UnionType":
        parts = [part for part in typing.get_args(tp) if part is not type(None)]
    found = typing.get_origin(parts[0]) or parts[0] if len(parts) == 1 else None
    return found if is_a(found, type) else None


def _written(owner) -> dict:
    """The annotations of a class or function, without a fault if a name is not there."""
    if sys.version_info >= (3, 14):
        import annotationlib

        try:
            return annotationlib.get_annotations(owner, format=annotationlib.Format.FORWARDREF)
        except Exception:  # `"Node" | None` is a fault as soon as it is asked for
            return {}
    if is_a(owner, types.FunctionType):
        return owner.__annotations__
    return vars(owner).get("__annotations__") or {}


def _is_own(node, name: str) -> bool:
    """Whether it is `self.name`."""
    return (
        isinstance(node, ast.Attribute)
        and node.attr == name
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    )


class _Tracer(StandIn):
    """A stand-in that remembers what was read from it."""

    def __init__(self, name):
        super().__init__(name)
        self.__dict__["_read"] = []

    def __getattr__(self, name):
        if not name.startswith("__") and name not in _COMMON:
            self.__dict__["_read"].append(name)
        return super().__getattr__(name)


class _Disguised(_Tracer):
    """A tracer that passes `isinstance` for the class that the annotation asks for."""

    __class__ = property(lambda self: self.__dict__["_as"])

    def __init__(self, name, cls):
        super().__init__(name)
        self.__dict__["_as"] = cls


def _wanted(hint):
    """The class of an object that the annotation allows, or None."""
    if typing.get_origin(hint) is typing.Annotated:
        hint = typing.get_args(hint)[0]
    origin = typing.get_origin(hint)
    union = origin is typing.Union or getattr(origin, "__name__", "") == "UnionType"
    for tp in typing.get_args(hint) if union else (hint,):
        if isinstance(tp, type) and by_type(tp)[0] == OBJECT:
            return tp
    return None


def _holds(value, wanted, depth: int = 0) -> bool:
    if value is wanted:
        return True
    if depth < 3 and type(value) in (list, tuple, set, frozenset):
        return any(_holds(v, wanted, depth + 1) for v in value)
    if depth < 3 and type(value) is dict:
        return any(_holds(v, wanted, depth + 1) for v in value.values())
    return False


def _trace(cls, func, params, hints, param, times: int = 1, at: int = 0):
    """(attributes that keep this argument, what was read from it), or None if it cannot be told.

    An argument like `*nodes` is passed `times` times, and the one at place `at` is followed. What
    stands before it is passed too.
    """
    optional = [param.name] if param.default is not param.empty else []
    if param.kind is param.VAR_POSITIONAL:
        before = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        optional = [p.name for p in before if p.default is not p.empty]
    wanted = _wanted(hints.get(param.name))
    makers = [lambda: _Tracer(param.name)]
    if wanted is not None:
        makers.append(lambda: _Disguised(param.name, wanted))
    for make, plan in itertools.product(makers, _PLANS):
        tracers = [make() for _ in range(times)]
        tracer = tracers[at]
        value = tracers if param.kind is param.VAR_POSITIONAL else tracer
        try:
            exc = _attempt(cls, func, params, hints, plan, optional, {param.name: value})
        except Exception:
            continue
        kept = [name for name, value in state(exc).items() if _holds(value, tracer)]
        return kept, tracer.__dict__["_read"]
    return None


def _passed(cls, params) -> tuple:
    """Verdicts on what the package's own calls pass: by argument, and by name for **kwargs.

    For an argument like `*nodes` it is {(number of nodes, place): verdicts}, as a
    class may keep the last one, or one only if there are two.
    """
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
                places = found.setdefault(name, {})
                for at, verdict in enumerate(value):
                    places.setdefault((len(value), at), []).append(verdict)
                continue
            elif kind is inspect.Parameter.VAR_KEYWORD:
                for key, verdict in value.items():
                    loose.setdefault(key, []).append(verdict)
                continue
            found.setdefault(name, []).append(value)
    return found, loose


def _argument(param, hints, func, passed, read) -> tuple:
    """The verdict on one argument that the exception keeps."""
    written, home = param.annotation, sys.modules.get(func.__module__)
    verdict = UNKNOWN, ""
    if param.name in hints:
        verdict = by_type(hints[param.name], module=home)
    elif isinstance(written, str):
        verdict = by_text(written, home)
    if verdict[0] == PLAIN:
        # `msg: str`, but the package passes an exception or a function: the call is what happens.
        given = [v for v in passed or () if isinstance(v[1], AnException) or _never_plain(v)]
        return worst(given) if given else verdict
    try:
        made = _guess(param, hints, "plain", ())
    except Exception:
        made = None
    if type(made).__module__.partition(".")[0] in ("httpx", "requests"):
        return PLAIN, ""  # a real one was tried
    calls = worst(passed) if passed else (UNKNOWN, "")
    if verdict[0] == OBJECT:
        return verdict
    if calls[0] == OBJECT:
        return calls
    if read:
        return OBJECT, f"an object, its .{read[0]} is used"
    if calls[0] == PLAIN:
        return calls
    if param.default is not param.empty and param.default is not None:
        return by_value(param.default)
    return worst([calls, verdict]) if calls[1] else verdict


def _never_plain(verdict) -> bool:
    return verdict[1] in _NEVER_PLAIN and not isinstance(verdict[1], Perhaps)


def carried(cls: type) -> dict:
    """{attribute: (verdict, why)} of what the class keeps and that is not plain."""
    found: dict = {}

    def add(name, verdict):
        if verdict[0] != PLAIN:
            found[name] = worst([verdict, found.get(name)])

    def keep(argument, kept, verdict):
        for name in _own(kept):
            add(f"args ({argument})" if name == "args" else name, verdict)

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
            # Not found is not gone: it may be deep inside, or need other values.
            named, lost = [], []
            for (times, at), verdicts in passed.get(param.name, {}).items():
                verdict = worst(verdicts)
                if verdict[0] == OBJECT or isinstance(verdict[1], AnException):
                    traced = _trace(cls, func, params, hints, param, times, at)
                    names = _own(traced[0]) if traced else []
                    for name in names:
                        add(name, verdict)
                    same = [_key(c) for c in getattr(verdict[1], "classes", ())]
                    (named if names else lost).append((verdict, same))
            for verdict in [v for v in lost if v not in named]:
                add("args", verdict[0])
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


def _own(kept) -> list:
    """The attributes to name: `args` only if the value is nowhere else."""
    return [name for name in kept if name != "args"] or list(kept)


def names_of(node) -> list:
    """The expressions that an `except` clause names."""
    if node is None:
        return []
    return list(node.elts) if isinstance(node, ast.Tuple) else [node]
