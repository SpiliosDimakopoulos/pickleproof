"""Sends one exception through the pickling that a worker pool uses."""

from __future__ import annotations

import re
import types
import warnings
from concurrent.futures import Future
from concurrent.futures.process import _ExceptionWithTraceback
from dataclasses import dataclass, field
from multiprocessing.reduction import ForkingPickler
from pickle import loads as _loads  # taken now: a test may patch it

OK = "ok"
CRASH = "crash"  # the pool breaks: loading fails in the parent, or the worker dies
UNSENDABLE = "unsendable"  # dumping fails in the worker: a pickling error arrives instead
REPLACED = "replaced"  # an exception of another class arrives, so an `except` for it misses
CHANGED = "changed"  # it arrives, but with another message or without some data

_DESCRIPTORS = (types.MemberDescriptorType, types.GetSetDescriptorType)
_NOT_DATA = {"characters_written"}
_MISSING = object()


def _worker_sets_traceback() -> bool:
    """Whether this Python sets __traceback__ on the exception in the worker, which can fail."""
    touched = []

    class Probe(Exception):
        def __setattr__(self, name, value):
            touched.append(name)

    try:
        _ExceptionWithTraceback(Probe(), None)
    except Exception:  # it is private and may change
        pass
    return "__traceback__" in touched


def _future_tests_truth() -> bool:
    """Whether this Python tests `if self._exception` (up to 3.12) and so loses a false one."""

    class Probe(Exception):
        def __bool__(self):
            return False

    future: Future = Future()
    future.set_exception(Probe())
    try:
        future.result(0)
    except Probe:
        return False
    return True


_SETS_TRACEBACK = _worker_sets_traceback()
_TESTS_TRUTH = _future_tests_truth()


@dataclass
class Result:
    cls: str
    outcome: str
    error_type: str = ""
    error: str = ""  # may contain values of the exception
    changes: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.outcome == OK

    @property
    def key(self) -> str:
        """The line that stands for this result in a baseline file."""
        return f"{self.cls} {self.outcome} {self.error_type or ','.join(self.changes)}"


def class_name(cls: type) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def state(exc: BaseException) -> dict:
    """Data on the exception: its __dict__ plus slots and fields of compiled classes."""
    found = {}
    for klass in type(exc).__mro__:
        for name, value in vars(klass).items():
            if (
                isinstance(value, _DESCRIPTORS)
                and not name.startswith("__")
                and name not in _NOT_DATA
            ):
                try:
                    found[name] = getattr(exc, name)
                except Exception:  # an unset slot
                    pass
    found.update(getattr(exc, "__dict__", None) or {})
    return found


def _text(exc: BaseException) -> str:
    try:
        text = str(exc)
    except Exception as err:
        text = f"<str failed: {type(err).__name__}>"
    return re.sub(r"0x[0-9a-fA-F]+", "0x", text)


def _made_twice(a: type, b: type) -> bool:
    """Whether a function made both, as Django's `lazy` makes a new class at each call."""
    return "<locals>" in a.__qualname__ and class_name(a) == class_name(b)


def _same(a, b, depth: int = 0) -> bool:
    """Compare plain values and containers; other objects count as equal if the type matches."""
    if type(a) is not type(b) and not _made_twice(type(a), type(b)):
        return False
    if isinstance(a, (str, bytes, int, bool, type(None))):
        return a == b
    if isinstance(a, float):
        return a == b or (a != a and b != b)
    if isinstance(a, (set, frozenset)) and all(
        isinstance(x, (str, bytes, int, float)) for x in a | b
    ):
        return a == b
    if depth < 4:
        if isinstance(a, (list, tuple)):
            return len(a) == len(b) and all(_same(x, y, depth + 1) for x, y in zip(a, b))
        if isinstance(a, dict):
            if len(a) != len(b):
                return False
            try:
                if all(k in b for k in a):
                    return all(_same(v, b[k], depth + 1) for k, v in a.items())
            except Exception:
                return True
            # A key that compares by identity is a new object there; the order stays.
            return all(_same(x, y, depth + 1) for x, y in zip(a.items(), b.items()))
    return True


def compare(cls: type, text: str, before: dict, got: object) -> list:
    """Names of what differs. Values are left out because they may be secrets."""
    if type(got) is not cls:
        return ["type"]
    changes = []
    if text != _text(got):
        changes.append("message")
    after = state(got)
    if changes:  # a changed message mostly comes from changed args; one mention is enough
        before, after = ({k: v for k, v in d.items() if k != "args"} for d in (before, after))
    for name in sorted(set(before) | set(after), key=str):
        if not _same(before.get(name, _MISSING), after.get(name, _MISSING)):
            changes.append(f"attribute {name}")
    return changes


def check(exc: BaseException) -> Result:
    """Pickle and unpickle `exc` as a process pool would, and report what arrives."""
    name = class_name(type(exc))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if _SETS_TRACEBACK:
            try:  # an immutable exception, such as a frozen dataclass, kills the worker here
                traceback = exc.__traceback__
                exc.__traceback__ = None
                BaseException.__setattr__(exc, "__traceback__", traceback)
            except Exception as err:
                return Result(
                    name,
                    CRASH,
                    type(err).__name__,
                    f"the worker cannot set __traceback__: {_text(err)}",
                )
        # Taken now because a __reduce__ may edit the exception's own __dict__.
        text, before = _text(exc), state(exc)
        try:
            data = bytes(ForkingPickler.dumps(exc))
        except KeyboardInterrupt:
            raise
        except BaseException as err:
            return Result(name, UNSENDABLE, type(err).__name__, _text(err))
        try:
            got = _loads(data)
            got.__cause__ = Exception()  # the executor sets the remote traceback here
        except KeyboardInterrupt:
            raise
        except BaseException as err:
            return Result(name, CRASH, type(err).__name__, _text(err))
        changes = compare(type(exc), text, before, got)
        if _TESTS_TRUTH:
            try:
                if not got:
                    changes.append("dropped because it is false")
            except KeyboardInterrupt:
                raise
            except BaseException as err:  # the worker or the parent stops on it
                return Result(name, CRASH, type(err).__name__, f"bool() of it fails: {_text(err)}")
        if not isinstance(got, type(exc)):
            why = "arrives instead, and an `except` for the class does not catch it"
            return Result(name, REPLACED, type(got).__name__, why)
    return Result(name, CHANGED if changes else OK, changes=changes)
