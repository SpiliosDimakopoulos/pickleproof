"""Exceptions with a value whose fields hold more than they show, or only what they show."""

import logging
import threading
from dataclasses import dataclass, field
from typing import Iterable, List, NamedTuple

Rows = Iterable[str]


class _Data(Exception):
    def __init__(self, message, data=None):
        super().__init__(message)
        self.data = data


@dataclass
class Session:
    id: str

    def __post_init__(self):
        self._lock = threading.Lock()


@dataclass
class Nested:
    id: str
    sessions: List[Session]


class Lazy(dict):
    """Asking it for anything is a fault, which must not hide the other warnings."""

    @property
    def _fields(self):
        raise RuntimeError("not yet")

    @property
    def id(self) -> str:
        self.thread = threading.Thread()
        return "a"


class Sessions(List[Session]):
    id = "a"


class Point(NamedTuple):
    id: str


@dataclass
class Cleaned:
    id: str
    tags: List[str] = field(default_factory=list)

    def __post_init__(self):
        self.id = self.id.strip()


class Calm:
    def __init__(self, id: str):
        self.id = id


class CalmBelow(Calm):
    limit: int = 3


class Batch:
    def __init__(self, rows: "Rows"):
        self.rows = rows


class Worker:
    thread: threading.Thread

    def __init__(self, id: str):
        self.id = id


def quiet(worker):
    worker.thread = threading.Thread()
    logging.getLogger("x").propagate = False
    quiet.calls = threading.Lock()


class Named(Exception):
    def __init__(self, calm: Calm, batch: Batch, worker: Worker):
        super().__init__(calm, batch, worker)
        self.calm = calm
        self.batch = batch
        self.worker = worker


class Client:
    def nested(self) -> Nested: ...
    def lazy(self) -> Lazy: ...
    def sessions(self) -> Sessions: ...
    def worker(self) -> Worker: ...
    def point(self) -> Point: ...
    def cleaned(self) -> Cleaned: ...


class OfNested(_Data):
    pass


class OfLazy(_Data):
    pass


class OfSessions(_Data):
    pass


class OfPoint(_Data):
    pass


class OfCleaned(_Data):
    pass


def nested(client: Client):
    found = client.nested()
    if found.id != "z":
        raise OfNested("x", found)


def lazy(client: Client):
    found = client.lazy()
    if found.id != "z":
        raise OfLazy("x", found)


def point(client: Client):
    found = client.point()
    if found.id != "z":
        raise OfPoint("x", found)


def cleaned(client: Client):
    found = client.cleaned()
    if found.id != "z":
        raise OfCleaned("x", found)


def sessions(client: Client):
    found = client.sessions()
    if found.id != "z":
        raise OfSessions("x", found)
