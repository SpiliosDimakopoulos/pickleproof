"""Copies an exception without its traceback, so that keeping it does not keep the test's objects.

No code of the exception's class runs: the copy is made by the built-in base class and gets the same
attributes. An exception that cannot be copied like that gives None.
"""

from __future__ import annotations

import types

_HEAP = 1 << 9  # flag of a class that is not built into the interpreter or an old-style extension
_GROUP = getattr(__import__("builtins"), "BaseExceptionGroup", ())
_FIELD = vars(BaseException)


def light(exc: BaseException, made: dict | None = None):
    made = {} if made is None else made
    if id(exc) in made:
        return made[id(exc)]
    cls = type(exc)
    if isinstance(exc, _GROUP) or len(made) > 20:
        return None
    for klass in cls.__mro__:
        if "__del__" in vars(klass):
            return None  # it would run twice
        if klass.__flags__ & _HEAP and any(
            isinstance(value, types.GetSetDescriptorType)
            and name not in ("__dict__", "__weakref__")
            for name, value in vars(klass).items()
        ):
            return None  # compiled, with data that cannot be reached from here
    base = next(k for k in cls.__mro__ if not k.__flags__ & _HEAP)
    try:
        copy = base.__new__(cls)
        made[id(exc)] = copy

        def value_of(value):
            if isinstance(value, BaseException):
                other = light(value, made)
                return value if other is None else other
            return value

        args = _FIELD["args"].__get__(exc, cls)
        _FIELD["args"].__set__(copy, tuple(map(value_of, args)))
        cause = _FIELD["__cause__"].__get__(exc, cls)
        if cause is not None:
            _FIELD["__cause__"].__set__(copy, light(cause, made))
        for klass in cls.__mro__:
            for value in vars(klass).values():
                if isinstance(value, types.MemberDescriptorType):
                    try:
                        held = value.__get__(exc, cls)
                    except AttributeError:  # an unset slot
                        continue
                    if held is None and not klass.__flags__ & _HEAP:
                        continue  # not set, which an OSError tells apart from None
                    value.__set__(copy, value_of(held))
        held = object.__getattribute__(exc, "__dict__")
        if held:
            mine = object.__getattribute__(copy, "__dict__")
            mine.update({name: value_of(value) for name, value in held.items()})
        return copy
    except Exception:
        made.pop(id(exc), None)
        return None
