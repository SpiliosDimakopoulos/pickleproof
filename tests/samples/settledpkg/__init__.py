"""What an exception keeps is settled by an enum that is not loaded, or by an `isinstance`."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from settledpkg.types import Color, Handle, Kind, Mixed

    from .types import Size as Length


class OfKind(Exception):
    def __init__(self, kind: Kind, color: Color | None, length: "Length"):
        super().__init__("no")
        self.kind, self.color, self.length = kind, color, length


class OfHandle(Exception):
    def __init__(self, handle: Handle):
        super().__init__("no")
        self.handle = handle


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
