"""Annotations that name what only a type checker imports. Before Python 3.14 this is no module."""

import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nowhere import Bar


class Keep:
    def __init__(self, bar: Bar):
        self.bar = bar


class Works:
    def __init__(self):
        self.lock = threading.Lock()


class Named(Exception):
    def __init__(self, keep: Keep = None, works: Works = None):
        super().__init__("x")
        self.keep, self.works = keep, works


class _Data(Exception):
    def __init__(self, message, data=None):
        super().__init__(message)
        self.data = data


class Used(_Data):
    pass


class Later(_Data):
    pass


class Client:
    def other(self) -> Bar: ...


def used(client: Client):
    found = client.other()
    if found.there:
        raise Used("x", found)


def later():
    raise Later("x", lambda: 1)
