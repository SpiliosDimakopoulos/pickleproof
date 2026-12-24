"""One class per case. Nothing here imports pickleproof."""

import dataclasses
import threading

from .loose.errors import Loose  # noqa: F401


class Fine(Exception):
    pass


class FineWithArgs(Exception):
    def __init__(self, message, code):
        super().__init__(message, code)
        self.code = code


class Base(Exception):
    pass


class Crash(Base):
    def __init__(self, message, *, response):
        super().__init__(message)
        self.response = response


class Refusing:
    def __setattr__(self, name, value):
        raise TypeError("immutable")


class Immutable(Refusing, Exception):
    pass


class Holder:
    class Nested(Exception):
        def __init__(self, a, b):
            super().__init__(a)


class Shop(Exception):
    pass


class ShopCrash(Shop):
    def __init__(self, message, *, code):
        super().__init__(message)


class ShopFine(Shop):
    """Survives through its __init__, which the usual fix does not call."""

    __slots__ = ("delay",)

    def __init__(self, delay):
        super().__init__(delay)
        self.delay = delay


class CrashChild(Crash):
    pass


class Prefix(Exception):
    def __init__(self, name):
        super().__init__(f"no such thing: {name}")


class LosesOptional(Exception):
    def __init__(self, message, hint=None):
        super().__init__(message)
        self.hint = hint

    def __reduce__(self):
        return type(self), self.args


class HoldsLock(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.lock = threading.Lock()


class Slotted(Exception):
    __slots__ = ("code",)

    def __init__(self, message, code=0):
        super().__init__(message)
        self.code = code


class Format(Exception):
    fmt = "{name} has no {thing}"

    def __init__(self, **kwargs):
        super().__init__(self.fmt.format(**kwargs))
        self.kwargs = kwargs


class NeedsNode(Exception):
    def __init__(self, node):
        super().__init__(node)
        self.status = node.status.upper


class FromNew(Exception):
    def __new__(cls, message, code):
        self = super().__new__(cls, message)
        self.code = code
        return self


class OsCrash(OSError):
    def __init__(self, path, *, reason):
        super().__init__(2, reason, path)


class Refuses(Exception):
    def __init__(self):
        raise RuntimeError("never made")


@dataclasses.dataclass(frozen=True)
class Frozen(Exception):
    code: int


class DropsConnection(Exception):
    """Like psycopg.Error, whose __reduce__ changes the __dict__ of the original."""

    def __init__(self, message, connection=None):
        super().__init__(message)
        self.connection = connection

    def __reduce__(self):
        cls, args, state = super().__reduce__()
        state["connection"] = None
        return cls, args, state


class ByKeyword(Exception):
    """Like fastapi.HTTPException: without super().__init__(), args has only what came by position."""

    def __init__(self, code, detail=None):
        self.code = code
        self.detail = detail


class ByKeywordUnused(ByKeyword):
    pass


class Many(Exception):
    """False without errors, like pip's HashErrors."""

    def __init__(self):
        super().__init__()
        self.errors = []

    def __bool__(self):
        return bool(self.errors)


class Rebuilt(Base):  # arrives as its parent, and `except Rebuilt` misses it
    def __reduce__(self):
        return Base, self.args


class BytesOnly(Exception):
    def __init__(self, response, content):
        if not isinstance(content, bytes):
            raise TypeError("content should be bytes")
        self.reason = response.reason.strip()


class NumberFirst(Exception):  # the first of *args is no value for `code`
    def __init__(self, code: int = 500, *args):
        self.code, self.args = code, args

    def __str__(self):
        return "HTTP %d" % self.code


def fail():
    raise ByKeyword(code=7, detail="v")
