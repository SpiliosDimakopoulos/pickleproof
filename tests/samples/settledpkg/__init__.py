"""What an exception keeps is settled by an enum that is not loaded, or by an `isinstance`."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from settledpkg.types import Aliased, Color, Faked, Handle, Inside, Kind, Mixed, Starred

    from .types import Size as Length

    try:
        from .types import Handle as Tried
    except ImportError:
        from .types import Kind as Tried

    if __debug__:
        from .types import Kind as Assigned
    else:
        Assigned = Tried


class OfKind(Exception):
    def __init__(self, kind: Kind, color: Color | None, length: "Length"):
        super().__init__("no")
        self.kind, self.color, self.length = kind, color, length


class OfHandle(Exception):
    def __init__(self, handle: Handle):
        super().__init__("no")
        self.handle = handle


class OfAliased(Exception):
    def __init__(self, aliased: Aliased):
        super().__init__("no")
        self.aliased = aliased


class OfTried(Exception):
    def __init__(self, tried: Tried):
        super().__init__("no")
        self.tried = tried


class OfAssigned(Exception):
    def __init__(self, assigned: Assigned):
        super().__init__("no")
        self.assigned = assigned


class OfWithStar(Exception):
    def __init__(self, inside: Inside):
        super().__init__("no")
        self.inside = inside


class OfStarred(Exception):
    def __init__(self, starred: Starred):
        super().__init__("no")
        self.starred = starred


class OfFaked(Exception):
    def __init__(self, faked: Faked):
        super().__init__("no")
        self.faked = faked


class OfMixed(Exception):
    def __init__(self, mixed: Mixed):
        super().__init__("no")
        self.mixed = mixed


class IsError(Exception):
    pass


class IsText(Exception):
    pass


class IsElse(Exception):
    pass


class IsOther(Exception):
    pass


class IsReplaced(Exception):
    pass


class IsCaught(Exception):
    pass


class IsNamed(Exception):
    pass


class IsMore(Exception):
    pass


class IsNarrow(Exception):
    pass


class Asked(type):
    def __subclasscheck__(cls, other):
        raise RuntimeError("asked")


class OfAsked(Exception, metaclass=Asked):
    pass


class IsAsked(Exception):
    pass


class IsLambda(Exception):
    pass


class IsSwapped(Exception):
    pass


def read(http):
    if isinstance(http, Exception):
        raise IsError(http)
    if http and isinstance(http, (str, bytes)):
        raise IsText(http)
    else:
        raise IsElse(http.headers)


def other(http):
    if isinstance(http, str) or http.headers:
        raise IsOther(http)


def replaced(http, connection):
    if isinstance(http, str):
        http = connection.request
        raise IsReplaced(http)
    return http.headers


def caught(http, connection):
    if isinstance(http, str):
        try:
            connection.open()
        except OSError as http:
            raise IsCaught(http)
    return http.headers


def named(http, connection):
    if isinstance(http, str) and (http := connection.request):
        raise IsNamed(http)
    return http.headers


def more(http):
    if isinstance(http, (str, OfHandle)):
        raise IsMore(http)
    return http.headers


def narrow(run):
    try:
        run()
    except OfHandle as error:
        if isinstance(error, Exception):
            raise IsNarrow(error)


def asked(error: Exception):
    if isinstance(error, OfAsked):
        raise IsAsked(error)


def late(http, connection):
    if isinstance(http, str):
        make = lambda http: IsLambda(http)  # noqa: E731
        raise make(connection)
    return http.headers


def swapped(http, connection):
    def swap():
        nonlocal http
        http = connection.request

    if isinstance(http, str):
        swap()
        raise IsSwapped(http)
    return http.headers
