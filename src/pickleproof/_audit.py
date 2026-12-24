"""Child process of the command: imports the package and checks its exception classes.

It writes one JSON line per event to stdout; what the package itself prints is discarded.
Each step is announced before it starts, so the parent knows what to skip after a hang or a crash.
"""

from __future__ import annotations

import ast
import importlib
import json
import os
import pkgutil
import re
import sys
import time
import warnings

# Tests, examples and vendored copies are not the package's own errors.
_SKIP = re.compile(
    r"(^|\.)(_?tests?|_?testing|conftest|__main__|setup|examples?|benchmarks?"
    r"|_?vendor(ed)?|test_[^.]*|[^.]*_tests?|_testbase)(\.|$)"
)


def subclasses(cls: type):
    for sub in type.__subclasses__(cls):
        yield sub
        yield from subclasses(sub)


def package_classes(name: str) -> list:
    """(name, class) of the package's exceptions, going by __module__."""
    found = {}
    for cls in subclasses(BaseException):
        module = cls.__module__ if isinstance(cls.__module__, str) else ""
        if (module == name or module.startswith(name + ".")) and not _SKIP.search(
            module[len(name) :]
        ):
            found.setdefault(f"{module}.{cls.__qualname__}", cls)
    return sorted(found.items())


def import_all(name: str, skip, say, deadline: float) -> set:
    """Import the modules of the package and return those that failed."""
    root = importlib.import_module(name)
    queue = [(name, getattr(root, "__path__", None))]
    listed, failed = {name}, set()
    while True:
        if not queue:  # folders without __init__.py, but only those that the package itself uses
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
            if not queue:
                return failed
        parent, path = queue.pop(0)
        try:
            children = sorted(pkgutil.iter_modules(path or []), key=lambda m: m.name)
        except Exception:
            continue
        for info in children:
            module = f"{parent}.{info.name}"
            if _SKIP.search(module[len(name) :]):
                continue
            if module in listed:
                continue
            listed.add(module)
            if module in skip:
                failed.add(module)
                say(event="failed", module=module, why="hung or killed the interpreter")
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
    """The module that failed to import and left the class behind, or an empty string."""
    parts = cls.__module__.split(".")
    for end in range(1, len(parts) + 1):
        module = ".".join(parts[:end])
        if module in failed and module not in sys.modules:
            return module
    return ""


def find_calls(name: str, classes: list, limit: float = 20) -> dict:
    """How the package's own code calls each class with keywords, as `_build.called` takes it."""
    named: dict = {}
    for _, cls in classes:
        named.setdefault(cls.__name__, []).append(cls)
    found: dict = {}
    if not named:
        return found
    mention = re.compile(r"\b(?:" + "|".join(map(re.escape, named)) + r")\s*\(")
    deadline = time.monotonic() + limit
    for module, loaded in sorted(sys.modules.items(), key=lambda item: item[0]):
        path = getattr(loaded, "__file__", None)
        if not (module + ".").startswith(name + ".") or not str(path).endswith(".py"):
            continue
        if time.monotonic() > deadline:
            break
        try:
            with open(path, encoding="utf-8") as file:
                source = file.read()
            nodes = ast.walk(ast.parse(source)) if mention.search(source) else ()
        except (OSError, ValueError, SyntaxError, RecursionError):
            continue
        for node in nodes:
            if not isinstance(node, ast.Call) or not node.keywords:
                continue
            called = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if (
                called not in named
                or any(isinstance(a, ast.Starred) for a in node.args)
                or any(k.arg is None for k in node.keywords)
            ):
                continue
            how = f"called {len(node.args)} {','.join(sorted(k.arg for k in node.keywords))}"
            for cls in named[called]:
                ways = found.setdefault(cls, [])
                if how not in ways and len(ways) < 8:
                    ways.append(how)
    return found


def check_class(cls: type) -> dict:
    """The worst result over the ways the class can be built."""
    from ._build import Unbuilt, build, called
    from ._check import CHANGED, CRASH, OK, UNSENDABLE, check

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
    by_keyword = ""
    if result.outcome in (OK, CHANGED):
        try:
            exc = called(cls, "by keyword")
            other = check(exc) if exc is not None else result
            by_keyword = other.outcome if other.outcome in (CRASH, UNSENDABLE) else ""
        except KeyboardInterrupt:
            raise
        except BaseException:
            pass
    return {
        "outcome": result.outcome,
        "how": how,
        "error_type": result.error_type,
        "error": result.error[:300],
        "changes": result.changes,
        "key": result.key,
        "by_keyword": by_keyword,
    }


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
    from ._fix import find_fix

    failing, healthy, cache = [], [], {}
    classes = package_classes(name)
    CALLS.update(find_calls(name, classes))
    for key, cls in classes:
        module = unusable(cls, failed)
        if module:
            why = f"{module} does not import"
            say(event="class", cls=key, outcome="not checked", error=why)
            continue
        if key in skip:
            say(
                event="class",
                cls=key,
                outcome="not checked",
                error="hung or killed the interpreter",
            )
            continue
        say(event="check", cls=key)
        row = check_class(cls)
        say(event="class", cls=key, module=cls.__module__, **row)
        if row["outcome"] == "ok":
            healthy.append(cls)
        if row["outcome"] in ("crash", "unsendable", "changed"):
            failing.append((key, cls, row))
    for key, cls, row in failing:
        if key in options["skip_fix"]:
            say(event="fix", cls=key, fix_on=None, why="trying one hung or killed the interpreter")
            continue
        say(event="try fix", cls=key)
        say(event="fix", cls=key, **find_fix(cls, name, healthy, cache))
    say(event="done")
    out.flush()
    os._exit(0)  # do not wait for threads the package started


if __name__ == "__main__":
    main()
