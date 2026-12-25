"""The suggested fix. It is tried on the class in memory before it is shown."""

from __future__ import annotations

from ._build import build, called
from ._check import OK, check, class_name

SNIPPET = """\
def _rebuild(cls, args, state):
    exc = cls.__new__(cls, *args)
    exc.__dict__.update(state)
    return exc

class {name}(...):
    def __reduce__(self):
        return _rebuild, (type(self), self.args, self.__dict__)"""

IMMUTABLE_SNIPPET = """\
class {name}(...):
    def __setattr__(self, name, value):
        if name in ("__traceback__", "__cause__", "__context__", "__suppress_context__"):
            return BaseException.__setattr__(self, name, value)  # Python sets these
        ...  # refuse the rest, as before"""
_PYTHON_SETS = ("__traceback__", "__cause__", "__context__", "__suppress_context__")


def _rebuild(cls, args, state):
    exc = cls.__new__(cls, *args)
    exc.__dict__.update(state)
    return exc


def _reduce(self):
    return _rebuild, (type(self), self.args, self.__dict__)


def package_bases(cls: type, package: str) -> list:
    """`cls` and its bases in the package, the most general first."""
    bases = [
        k
        for k in cls.__mro__
        if issubclass(k, BaseException)
        and (k.__module__ == package or k.__module__.startswith(package + "."))
    ]
    return bases[::-1] or [cls]


def instance(cls: type, how: str) -> BaseException:
    if how.startswith(("called ", "by ")):
        exc = called(cls, how)
        if exc is not None:
            return exc
        raise LookupError(how)
    for name, exc in build(cls):
        if name == how:
            return exc
    raise LookupError(how)


def apply(cls: type, kind: str = "reduce"):
    """Patch the class and return a function that undoes it."""
    if kind == "setattr":
        refuse = vars(cls)["__setattr__"]

        def __setattr__(self, name, value):
            if name in _PYTHON_SETS:
                BaseException.__setattr__(self, name, value)
            else:
                refuse(self, name, value)

        cls.__setattr__ = __setattr__
        return lambda: setattr(cls, "__setattr__", refuse)
    had = "__reduce__" in vars(cls)
    old = vars(cls).get("__reduce__")
    cls.__reduce__ = _reduce

    def undo():
        if had:
            cls.__reduce__ = old
        else:
            del cls.__reduce__

    return undo


def survives(cls: type) -> bool:
    try:
        return all(check(exc).ok for _, exc in build(cls))
    except Exception:
        return False


def harmed(target: type, healthy: list, cache: dict) -> str:
    """A healthy subclass that the fix on `target` would break, or an empty string."""
    if id(target) not in cache:
        undo = apply(target)
        try:
            cache[id(target)] = next(
                (c.__qualname__ for c in healthy if issubclass(c, target) and not survives(c)), ""
            )
        finally:
            undo()
    return cache[id(target)]


def find_fix(
    cls: type, package: str, healthy: list = (), cache: dict | None = None, names: dict | None = None
) -> dict:
    """The class to put the fix on, or the reason why there is none.

    `names` has by id where a class is, if its own name does not lead to it.
    """
    names = names or {}
    cache = {} if cache is None else cache
    why = ""
    owner = next((k for k in cls.__mro__ if "__setattr__" in vars(k)), None)
    if owner and (owner.__module__ + ".").startswith(package + "."):  # possibly a mixin
        if getattr(getattr(owner, "__dataclass_params__", None), "frozen", False):
            return {
                "fix_on": None,
                "why": "a frozen dataclass refuses what Python itself sets; drop frozen=True",
            }
        undo = apply(owner, "setattr")
        try:
            if survives(cls):
                on = names.get(id(owner)) or class_name(owner)
                return {"fix_on": on, "fix_kind": "setattr"}
        finally:
            undo()
    for target in package_bases(cls, package):
        try:
            undo = apply(target)
        except (TypeError, AttributeError) as err:
            why = f"cannot patch the class: {err}"[:200]
            continue
        try:
            results = [check(exc) for _, exc in build(cls)]
        except Exception as err:
            why = f"{type(err).__name__}: {err}"[:200]
            continue
        finally:
            undo()
        bad = [r for r in results if r.outcome != OK]
        if not bad:
            victim = harmed(target, healthy, cache)
            if victim:
                why = f"on {target.__qualname__} it would harm {victim}"
                continue
            return {"fix_on": names.get(id(target)) or class_name(target)}
        why = f"{bad[0].outcome}: {bad[0].error or ', '.join(bad[0].changes)}"[:200]
    return {"fix_on": None, "why": why}
