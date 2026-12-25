"""Child process of the command: imports the package and checks its exception classes.

It writes one JSON line per event to stdout; what the package itself prints is discarded.
Each step is announced before it starts, so the parent knows what to skip after a hang or a crash.
"""

from __future__ import annotations

import ast
import gc
import importlib
import json
import os
import pkgutil
import re
import sys
import time
import tokenize
import types
import warnings

from ._carries import (
    ARGS,
    OBJECT,
    OPEN,
    PLAIN,
    SET,
    UNKNOWN,
    AnException,
    Reader,
    carried,
    is_a,
    names_of,
    worst,
)

# Tests, examples and vendored copies are not the package's own errors.
_SKIP = re.compile(
    r"(^|\.)(_?tests?|_?testing|conftest|__main__|setup|examples?|benchmarks?"
    r"|_?vendor(ed)?|test_[^.]*|[^.]*_tests?|_testbase)(\.|$)"
)


def subclasses(cls: type):
    for sub in type.__subclasses__(cls):
        yield sub
        yield from subclasses(sub)


def leads_here(cls: type) -> bool:
    """Whether the name of the class leads to it, which is how pickle finds a class."""
    target = sys.modules.get(cls.__module__)
    try:
        for part in cls.__qualname__.split("."):
            target = getattr(target, part)
    except KeyboardInterrupt:
        raise
    except BaseException:
        return False
    return target is cls


def places(name: str) -> dict:
    """{id of a class: the first (module, attribute) of the package that holds it}"""
    found: dict = {}
    for module, loaded in sorted(sys.modules.items(), key=lambda item: item[0]):
        inside = (module + ".").startswith(name + ".") and is_a(loaded, types.ModuleType)
        if inside and not _SKIP.search(module[len(name) :]):
            for attribute, value in list(vars(loaded).items()):
                if is_a(value, type):
                    found.setdefault(id(value), (module, attribute))
    return found


def package_classes(name: str, where: dict) -> list:
    """(name, class) of the package's exceptions, going by __module__.

    Two classes can say that they have the same name. It goes to the one that it leads to, and the
    others are named by the place where they are, as `places` has it.
    """
    gc.collect()  # attrs and dataclasses replace a class to give it slots and leave the first one behind
    found = {}
    for cls in subclasses(BaseException):
        module = cls.__module__ if isinstance(cls.__module__, str) else ""
        if (module == name or module.startswith(name + ".")) and not _SKIP.search(
            module[len(name) :]
        ):
            # A class with several bases comes more than once.
            found.setdefault(f"{module}.{cls.__qualname__}", {})[id(cls)] = cls
    named = {}
    for key, same in found.items():
        first = next(iter(same.values()))
        named[key] = next(filter(leads_here, same.values()), first) if len(same) > 1 else first
    for key, same in found.items():
        for cls in same.values():
            if cls is not named[key] and id(cls) in where:
                at = first = ".".join(where[id(cls)])
                number = 1
                while at in named or at in found:  # another class has this name
                    number += 1
                    at = f"{first} ({number})"
                named[at] = cls
    return sorted(named.items())


def _folders(path) -> list:
    """(name, folder) of the subfolders without __init__.py that hold modules at some depth."""
    found = []
    for base in path or []:
        try:
            inside = sorted(e.path for e in os.scandir(base) if e.is_dir())
        except OSError:
            continue
        for folder in inside:
            name = os.path.basename(folder)
            if name == "__pycache__" or name.startswith("."):
                continue
            if any(f.partition(".")[0] == "__init__" for f in os.listdir(folder)):
                continue
            if any(next(pkgutil.iter_modules([at]), None) for at, _, _ in os.walk(folder)):
                found.append((name, folder))
    return found


def import_all(name: str, skip, say, deadline: float) -> set:
    """Import the modules of the package and return those that failed."""
    root = importlib.import_module(name)
    queue = [(name, getattr(root, "__path__", None))]
    listed, failed = {name}, set()
    loose, seen = [], set()  # folders without __init__.py come after the rest of the package
    while True:
        if not queue:
            for module, loaded in sorted(sys.modules.items(), key=lambda item: item[0]):
                if (
                    module.startswith(name + ".")
                    and module not in listed
                    and getattr(loaded, "__file__", None) is None
                    and getattr(loaded, "__path__", None)
                    and not _SKIP.search(module[len(name) :])
                ):
                    queue.append((module, list(loaded.__path__)))
                    listed.add(module)
            while loose and not queue:
                module, folder = loose.pop(0)
                if module not in listed:
                    listed.add(module)
                    queue.append((module, [folder]))
            if not queue:
                return failed
        parent, path = queue.pop(0)
        try:
            children = sorted(pkgutil.iter_modules(path or []), key=lambda m: m.name)
            folders = _folders(path)
        except Exception:
            continue
        for folder_name, folder in folders:
            module, real = f"{parent}.{folder_name}", os.path.realpath(folder)
            if real in seen:
                continue
            seen.add(real)
            if _SKIP.search(module[len(name) :]):
                say(event="left out", module=module)
            elif not folder_name.isidentifier():
                say(event="left out", module=module, why="no `import` can name this folder")
            else:
                loose.append((module, folder))
        for info in children:
            module = f"{parent}.{info.name}"
            if _SKIP.search(module[len(name) :]):
                say(event="left out", module=module)
                continue
            if module in listed:
                continue
            listed.add(module)
            if module in skip:
                failed.add(module)
                say(event="failed", module=module, why="hung, took the memory or killed the interpreter")
                continue
            if time.monotonic() > deadline:
                say(event="cut", module=module)
                return failed
            say(event="import", module=module)
            try:
                loaded = importlib.import_module(module)
            except KeyboardInterrupt:
                raise
            except BaseException as err:
                failed.add(module)
                say(event="failed", module=module, why=f"{type(err).__name__}: {err}"[:200])
                continue
            if info.ispkg:
                queue.append((module, getattr(loaded, "__path__", None)))


def unusable(cls: type, failed: set) -> str:
    """The module or package that failed to import and left the class behind, or an empty string."""
    parts = cls.__module__.split(".")
    for end in range(1, len(parts) + 1):
        module = ".".join(parts[:end])
        if module in failed and module not in sys.modules:
            return module
    return ""


_SCOPES = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Lambda,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)
_UNKNOWN = object()
DEPENDS = "depends"  # fine with made-up arguments, but it keeps an object that may not pickle


class _Calls(ast.NodeVisitor):
    """Finds the calls with keywords whose class is certain, and says how they pass arguments.

    A name that a function binds itself is unknown, unless it does so with one import. So is a name
    that the module binds more than once.
    """

    def __init__(self, module, tree, deadline: float, ours: dict):
        self.module, self.deadline = module, deadline
        self.scopes: list = []  # (is a class body, name -> object)
        self.around: list = []  # the nodes of these scopes
        self.handlers: list = []  # (name, what the `except` clause catches)
        self.ours: dict = ours  # id -> class
        self.found: list = []  # (class, how)
        self.rebound = {
            n for node in ast.walk(tree) if isinstance(node, ast.Global) for n in node.names
        }
        self._bound(tree, self.rebound)

    def _imported(self, node) -> dict:
        found = {}
        for alias in node.names:
            if isinstance(node, ast.ImportFrom):
                package = getattr(self.module, "__package__", None) or ""
                base = package.rsplit(".", node.level - 1)[0] if node.level else ""
                full = ".".join(filter(None, (base, node.module)))
                value = _member(sys.modules.get(full), alias.name)
                if value is _UNKNOWN:
                    value = sys.modules.get(f"{full}.{alias.name}", _UNKNOWN)
                found[alias.asname or alias.name] = value
            else:
                name = alias.name if alias.asname else alias.name.partition(".")[0]
                found[alias.asname or name] = sys.modules.get(name, _UNKNOWN)
        return found

    def _bound(self, scope, twice: set | None = None) -> dict:
        names: dict = {}
        free = set()

        def bind(name, value=_UNKNOWN):
            if name in names:
                value = _UNKNOWN
                if twice is not None:
                    twice.add(name)
            names[name] = value

        todo = list(ast.iter_child_nodes(scope))
        while todo:
            node = todo.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bind(node.name)
            elif isinstance(node, ast.arg):
                bind(node.arg)
            elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                bind(node.id)
            elif isinstance(node, ast.ExceptHandler) and node.name:
                bind(node.name)
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                free.update(node.names)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for name, value in self._imported(node).items():
                    bind(name, value)
            elif type(node).__name__ in ("MatchAs", "MatchStar", "MatchMapping"):
                bind(getattr(node, "name", None) or getattr(node, "rest", None))
            if not isinstance(node, _SCOPES):
                todo.extend(ast.iter_child_nodes(node))
            elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for inner in ast.walk(node):  # `:=` in a comprehension binds outside of it
                    if isinstance(inner, ast.NamedExpr):
                        bind(inner.target.id)
        # A `global` or `nonlocal` name is rebound somewhere, so it is not certain either.
        return {**names, **dict.fromkeys(free, _UNKNOWN)}

    def _resolve(self, node):
        if isinstance(node, ast.Attribute):
            return _member(self._resolve(node.value), node.attr)
        if not isinstance(node, ast.Name):
            return _UNKNOWN
        for depth, (is_class, names) in enumerate(reversed(self.scopes)):
            if node.id in names and not (is_class and depth):  # methods do not see the class body
                return names[node.id]
        if node.id in self.rebound:
            return _UNKNOWN
        return vars(self.module).get(node.id, _UNKNOWN)

    def visit(self, node):
        if time.monotonic() > self.deadline:
            raise TimeoutError
        if not isinstance(node, _SCOPES):
            return super().visit(node)
        body = []
        for name, value in ast.iter_fields(node):
            if name == "args":  # defaults and annotations belong to the scope outside
                for default in (*value.defaults, *filter(None, value.kw_defaults)):
                    self.visit(default)
            elif name in ("body", "elt", "key", "value", "generators"):
                body += value if isinstance(value, list) else [value]
            elif name in ("decorator_list", "bases"):
                for outer in value:
                    self.visit(outer)
        self.scopes.append((isinstance(node, ast.ClassDef), self._bound(node)))
        self.around.append(node)
        try:
            for inner in body:
                self.visit(inner)
        finally:
            self.scopes.pop()
            self.around.pop()

    def _judge(self, node) -> tuple:
        try:
            return Reader(self.module, self._resolve, self.around).judge(node)
        except RecursionError:
            return UNKNOWN, ""

    def visit_ExceptHandler(self, node):
        caught = [self._resolve(n) for n in names_of(node.type)]
        self.handlers.append((node.name, caught))
        try:
            self.generic_visit(node)
        finally:
            self.handlers.pop()

    def visit_Assign(self, node):
        for target in node.targets:
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
                for cls in self._exceptions(target.value.id):
                    was = SET.setdefault(id(cls), {}).get(target.attr)
                    found = self._judge(node.value)
                    if found[0] != PLAIN:
                        why = f"{found[1] or 'unknown'}, set in {self.module.__name__}"
                        if isinstance(found[1], AnException):
                            why = AnException(found[1].classes, why)
                        SET[id(cls)][target.attr] = worst([was, (found[0], why)])
        self.generic_visit(node)

    def _exceptions(self, name: str) -> list:
        """The package's exceptions that the variable may hold."""
        functions = [n for n in self.around if not isinstance(n, ast.ClassDef)]
        if name == "self":
            if not functions or getattr(functions[0], "name", "") in ("__init__", "__new__"):
                return []  # building it shows that
            owner = self.module
            for node in self.around[: self.around.index(functions[0])]:
                owner = _member(owner, node.name)
            return [owner] if id(owner) in self.ours else []
        found = []
        for held, caught in reversed(self.handlers):
            if held == name:
                found += caught
                break
        for node in ast.walk(functions[-1]) if functions else ():
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                if any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
                    found.append(self._resolve(node.value.func))
        return [cls for cls in found if id(cls) in self.ours]

    def visit_Raise(self, node):
        target = self._resolve(node.exc)
        if id(target) in self.ours:  # `raise Error` without a call
            ARGS.setdefault(id(target), []).append(([], {}))
        self.generic_visit(node)

    def visit_Call(self, node):
        target = self._resolve(node.func)
        written_out = all(k.arg for k in node.keywords) and not any(
            isinstance(a, ast.Starred) for a in node.args
        )
        if id(target) in self.ours:
            calls = ARGS.setdefault(id(target), [])
            if not written_out:
                OPEN.add(id(target))
            elif len(calls) < 200:
                args = [self._judge(a) for a in node.args]
                calls.append((args, {k.arg: self._judge(k.value) for k in node.keywords}))
        if node.keywords and written_out:
            args = [_literal(a) for a in node.args]
            args += [f"{k.arg}={_literal(k.value)}" for k in node.keywords]
            self.found.append((target, f"called ({', '.join(args)})"))
        self.generic_visit(node)


def _member(owner, name: str):
    """What `owner.name` is, without running code of the package."""
    if is_a(owner, types.ModuleType):
        return vars(owner).get(name, _UNKNOWN)
    if is_a(owner, type):
        return next((vars(k)[name] for k in owner.__mro__ if name in vars(k)), _UNKNOWN)
    return _UNKNOWN


def _literal(node) -> str:
    """The value as source, or `...` if only running the package would tell."""
    try:
        value = ast.literal_eval(node)
        text = repr(value)
        if value is ...:
            return text  # "Ellipsis", as `...` stands for what is not known
        ast.literal_eval(text)
    except Exception:
        return "..."
    return text if len(text) <= 200 else "..."


def _shape(how: str) -> tuple:
    call = ast.parse("f" + how[len("called ") :], mode="eval").body
    return len(call.args), tuple(sorted(k.arg for k in call.keywords))


def find_calls(name: str, classes: list, failed: set, limit: float = 20, most: int = 8) -> tuple:
    """How the package's own code calls each class with keywords, as `_build.called` takes it.

    Returns {id of the class: calls} and the first module that was not read to its end. A class
    has at most `most` calls, first those that pass other arguments and then those with other values.
    """
    ours = {id(cls): cls for _, cls in classes}
    found: dict = {}
    cut_at = ""
    if not ours:
        return found, cut_at
    modules = [
        (module, loaded)
        for module, loaded in sorted(sys.modules.items(), key=lambda item: item[0])
        if is_a(loaded, types.ModuleType) and (module + ".").startswith(name + ".")
    ]
    names = {cls.__name__ for _, cls in classes}
    names.update(k for _, m in modules for k, v in list(vars(m).items()) if id(v) in ours)
    mention = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(names))) + r")\b")
    deadline = time.monotonic() + limit
    for module, loaded in modules:
        path = vars(loaded).get("__file__")
        if module in failed or _SKIP.search(module[len(name) :]) or not str(path).endswith(".py"):
            continue
        try:
            if time.monotonic() > deadline or os.path.getsize(path) > 2_000_000:
                cut_at = cut_at or module
                continue
            with tokenize.open(path) as file:
                source = file.read()
            if not mention.search(source):
                continue
            tree = ast.parse(source)
            calls = _Calls(loaded, tree, deadline, ours)
            try:
                calls.visit(tree)
            except TimeoutError:
                cut_at = cut_at or module
        except (OSError, ValueError, SyntaxError, RecursionError, MemoryError):
            continue
        except Exception:  # an object of the package that does not let itself be looked at
            cut_at = cut_at or module
            continue
        for cls, how in calls.found:
            if id(cls) in ours and len(found.setdefault(id(cls), {})) < 200:
                found[id(cls)][how] = None
    for key, ways in found.items():
        first: dict = {}
        for how in ways:
            first.setdefault(_shape(how), how)
        found[key] = [*first.values(), *(h for h in ways if h not in first.values())][:most]
    return found, cut_at


def check_class(cls: type) -> dict:
    """The worst result over the ways the class can be built."""
    from ._build import Unbuilt, build, called
    from ._check import CHANGED, CRASH, OK, REPLACED, UNSENDABLE, check

    rank = {OK: 0, CHANGED: 1}
    best = None
    try:
        for how, exc in build(cls):
            result = check(exc)
            if best is None or rank.get(result.outcome, 2) > rank.get(best[1].outcome, 2):
                best = (how, result)
            if rank.get(result.outcome, 2) == 2:
                break
    except KeyboardInterrupt:
        raise
    except BaseException as err:
        if best is None:
            why = str(err) if isinstance(err, Unbuilt) else f"{type(err).__name__}: {err}"
            return {"outcome": "not checked", "error": why[:200]}
    if best is None:
        return {"outcome": "not checked", "error": "no way to build it"}
    how, result = best
    carries = {}
    if result.outcome in (OK, CHANGED):
        try:
            carries = carried(cls)
        except KeyboardInterrupt:
            raise
        except BaseException:
            pass
    by_keyword = ""
    if result.outcome in (OK, CHANGED):
        try:
            exc = called(cls, "by keyword")
            other = check(exc) if exc is not None else result
            by_keyword = other.outcome if other.outcome in (CRASH, UNSENDABLE, REPLACED) else ""
        except KeyboardInterrupt:
            raise
        except BaseException:
            pass
    kept = {k: why or "unknown" for k, (what, why) in carries.items() if what == OBJECT}
    return {
        "outcome": DEPENDS if kept and result.ok else result.outcome,
        "how": how,
        "error_type": result.error_type,
        "error": result.error[:300],
        "changes": result.changes,
        "key": result.key,
        "by_keyword": by_keyword,
        "carries": kept,
        "unsure": {k: why or "unknown" for k, (what, why) in carries.items() if what != OBJECT},
    }


def exceptions_inside(rows: list) -> list:
    """What a class keeps if that is another exception of the package which itself cannot travel.

    `rows` has (class, row) and is updated; returns the (class, row) that changed.
    """
    bad, changed = {}, {}
    named: dict = {}
    for cls, _ in rows:
        named.setdefault(cls.__name__, []).append(cls)
    while True:
        before = len(bad)
        for cls, row in rows:
            if row["outcome"] == "crash":
                bad[id(cls)] = "breaks the pool"
            elif row["outcome"] == "unsendable":
                bad[id(cls)] = "cannot be sent"
            elif row.get("carries"):
                bad[id(cls)] = "keeps an object"
        if len(bad) == before:
            return list(changed.values())
        for cls, row in rows:
            for attribute, why in list((row.get("unsure") or {}).items()):
                for held in getattr(why, "classes", ()):
                    # An annotation that cannot be evaluated gives only the name.
                    meant = named.get(held, []) if isinstance(held, str) else [held]
                    if meant and all(id(one) in bad for one in meant):
                        text = f"{meant[0].__name__}, an exception that itself {bad[id(meant[0])]}"
                        row["carries"][attribute] = text + why.where
                        del row["unsure"][attribute]
                        if row["outcome"] == "ok":
                            row["outcome"] = DEPENDS
                        changed[id(cls)] = cls, row
                        break


def main() -> None:
    options = json.loads(sys.argv[1])
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.dup2(null, 2)
    warnings.simplefilter("ignore")

    def say(**event) -> None:
        out.write(json.dumps(event) + "\n")
        out.flush()

    name, skip = options["name"], set(options["skip"])
    say(event="import", module=name)
    try:
        root = importlib.import_module(name)
        folders = list(getattr(root, "__path__", None) or [])
        say(event="found", path=folders[0] if folders else getattr(root, "__file__", None))
        failed = import_all(name, skip, say, time.monotonic() + options["import_budget"])
    except BaseException as err:
        say(event="fatal", why=f"{type(err).__name__}: {err}"[:300])
        out.flush()
        os._exit(0)
    from ._build import CALLS
    from ._check import class_name
    from ._fix import find_fix

    say(event="imported")
    failing, healthy, checked, cache, elsewhere = [], [], [], {}, {}
    try:
        where = places(name)
        classes = package_classes(name, where)
        calls, cut_at = find_calls(name, classes, failed)
    except BaseException as err:
        say(event="fatal", why=f"cannot read the package: {type(err).__name__}: {err}"[:300])
        os._exit(0)
    CALLS.update(calls)
    names = {id(cls): key for key, cls in classes}
    if cut_at:
        say(event="calls cut", module=cut_at)
    for key, cls in classes:
        module = unusable(cls, failed)
        # A module that loaded before its package failed is whole, and so are its classes.
        if module and (cls.__module__ in failed or cls.__module__ not in sys.modules):
            why = f"{module} does not import"
            say(event="class", cls=key, outcome="not checked", error=why)
            continue
        if key in skip:
            say(
                event="class",
                cls=key,
                outcome="not checked",
                error="hung, took the memory or killed the interpreter",
            )
            continue
        say(event="check", cls=key)
        row = check_class(cls)
        if module:
            row["behind"] = module
        at = () if leads_here(cls) else where.get(id(cls), ())
        if at:
            row["at"], row["found_as"] = at, ".".join(at)
            elsewhere[id(cls)] = row["found_as"]
        if key != class_name(cls):
            row["calls_itself"] = class_name(cls)
            if "key" in row:
                row["key"] = key + row["key"][len(class_name(cls)) :]
        checked.append((cls, row))
        say(event="class", cls=key, module=cls.__module__, **row)
        if row["outcome"] in ("ok", DEPENDS):
            healthy.append(cls)
        if row["outcome"] in ("crash", "unsendable", "replaced", "changed"):
            failing.append((key, cls, row))
    for cls, row in exceptions_inside(checked):
        kept = {name: row[name] for name in ("outcome", "carries", "unsure")}
        say(event="inside", cls=names[id(cls)], **kept)
    for key, cls, row in failing:
        if key in options["skip_fix"]:
            say(event="fix", cls=key, fix_on=None, why="trying one hung, took the memory or killed the interpreter")
            continue
        say(event="try fix", cls=key)
        say(event="fix", cls=key, **find_fix(cls, name, healthy, cache, elsewhere))
    say(event="done")
    out.flush()
    os._exit(0)  # do not wait for threads the package started


if __name__ == "__main__":
    main()
