"""Exceptions with an object whose annotation does not tell all that the object keeps."""

import threading
from dataclasses import dataclass
from typing import Iterable


class _Data(Exception):
    def __init__(self, message, data=None):
        super().__init__(message)
        self.data = data


class Backend:
    def __init__(self, label: str):
        self.label = label


class LockedBackend(Backend):
    def __init__(self, label: str):
        super().__init__(label)
        self.lock = threading.Lock()


class Batch:
    def __init__(self, rows: Iterable[str]):
        self.rows = rows


class Calm:
    def __init__(self, label: str):
        self._label = label

    label = property(lambda self: self._label)


class QuietCalm(Calm):
    def shout(self):
        return self.label.upper()


def ensure(func):
    def call(self):
        return func(self)

    return call


class Wrapped:
    def __init__(self, label: str):
        self.label = label

    @ensure
    def call(self):
        self.lock = threading.Lock()


class Named(Exception):
    def __init__(
        self,
        backend: Backend = None,
        batch: Batch = None,
        calm: Calm = None,
        wrapped: Wrapped = None,
    ):
        super().__init__("x")
        self.backend, self.batch, self.calm, self.wrapped = backend, batch, calm, wrapped


@dataclass
class Session:
    id: str

    def __post_init__(self):
        self._lock = threading.Lock()


@dataclass
class Account:
    id: str
    name: str = None


class Registry(dict):
    def __init__(self):
        super().__init__()
        self.lock = threading.Lock()

    def find_all(self):
        return list(self)


class Response:
    def __init__(self):
        self.status = 200
        self.lock = threading.Lock()

    def __getstate__(self):
        return {"status": self.status}


class Client:
    def session(self) -> Session:
        return Session("a")

    def account(self) -> Account:
        return Account("a")

    def registry(self) -> Registry:
        return Registry()

    def get(self) -> Response:
        return Response()


class OfSession(_Data):
    pass


class OfAccount(_Data):
    pass


class OfRegistry(_Data):
    pass


class OfResponse(_Data):
    pass


def session(client: Client):
    found = client.session()
    if found.id != "z":
        raise OfSession("x", found)


def account(client: Client):
    found = client.account()
    if found.id != "z":
        raise OfAccount("x", found)


def registry(client: Client):
    found = client.registry()
    if found.find_all():
        raise OfRegistry("x", found)


def response(client: Client):
    found = client.get()
    if found.status != 200:
        raise OfResponse("x", found)
