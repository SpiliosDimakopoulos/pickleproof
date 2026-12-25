class Public(Exception):
    """What callers catch."""


Public.__module__ = "namepkg"


class _Private(Public, AttributeError):
    """Shown in tracebacks as the public one."""


_Private.__module__ = "namepkg"
_Private.__qualname__ = _Private.__name__ = "Public"


class _Renamed(Exception):
    """The name that it is given does not exist."""


_Renamed.__qualname__ = _Renamed.__name__ = "Elsewhere"


def make(text):
    class Made(Exception):
        __doc__ = text

    return Made


First, Second = make("one"), make("two")


def fine(*args):
    return _Back(*args)


class _Back(Public, KeyError):
    """Not found by its name, but it says how it is made."""

    def __reduce__(self):
        return fine, self.args


_Back.__module__ = "namepkg"
_Back.__qualname__ = _Back.__name__ = "Public"
