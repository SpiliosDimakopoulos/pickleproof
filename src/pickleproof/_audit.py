"""Child process of the command: imports the package and checks its exception classes.

It writes one JSON line per event to stdout; what the package itself prints is discarded.
Each step is announced before it starts, so the parent knows what to skip after a hang or a crash.
"""

from __future__ import annotations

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


def import_all(name: str, skip, say, deadline: float) -> None:
    root = importlib.import_module(name)
    queue = [(name, getattr(root, "__path__", None))]
    while queue:
        parent, path = queue.pop(0)
        try:
            children = sorted(pkgutil.iter_modules(path or []), key=lambda m: m.name)
        except Exception:
            continue
        for info in children:
            module = f"{parent}.{info.name}"
            if _SKIP.search(module[len(name) :]):
                continue
            if module in skip:
                say(event="failed", module=module, why="hung or killed the interpreter")
                continue
            if time.monotonic() > deadline:
                say(event="cut", module=module)
                return
            say(event="import", module=module)
            try:
                loaded = importlib.import_module(module)
            except KeyboardInterrupt:
                raise
            except BaseException as err:
                say(event="failed", module=module, why=f"{type(err).__name__}: {err}"[:200])
                continue
            if info.ispkg:
                queue.append((module, getattr(loaded, "__path__", None)))


def check_class(cls: type) -> dict:
    """The worst result over the ways the class can be built."""
    from ._build import Unbuilt, build
    from ._check import CHANGED, OK, check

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
    return {
        "outcome": result.outcome,
        "how": how,
        "error_type": result.error_type,
        "error": result.error[:300],
        "changes": result.changes,
        "key": result.key,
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
        import_all(name, skip, say, time.monotonic() + options["import_budget"])
    except BaseException as err:
        say(event="fatal", why=f"{type(err).__name__}: {err}"[:300])
        out.flush()
        os._exit(0)
    from ._fix import find_fix

    failing, healthy, cache = [], [], {}
    for key, cls in package_classes(name):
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
