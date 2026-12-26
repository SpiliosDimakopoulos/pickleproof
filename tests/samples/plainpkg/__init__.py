"""Exceptions that keep an object of the package which pickles, and others that look the same."""

from __future__ import annotations

import functools
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, TypeVar

T = TypeVar("T")


class Hint:  # keeps two texts
    __slots__ = ("action", "detail")

    def __init__(self, action: str, *, detail: str | None = None) -> None:
        """Say what to do."""
        self.action = action
        self.detail = detail


class Note:  # keeps a text and some of the above
    def __init__(self, message: str, hints: tuple[Hint, ...] = ()):
        self.message = message
        self.hints: tuple[Hint, ...] = hints
        self.shown = 0

    def text(self) -> str:
        return self.message

    __repr__ = text


class Untold(Note):  # more than its own class shows
    pass


class NoWord:
    def __init__(self, message):
        self.message = message


class AnyThing:
    def __init__(self, message: Any):
        self.message = message


class Works:
    def __init__(self, message: str):
        self.message = message
        self.lock = threading.Lock()


class SetsLater:
    def __init__(self, message: str):
        self.message = message

    def start(self):
        self.lock = threading.Lock()


class SetsInside:
    def __init__(self, message: str):
        self.message = message

    def start(self):
        def inner():
            self.lock = threading.Lock()

        inner()


class Remembers:
    def __init__(self, message: str):
        self.message = message

    def start(self):
        self.__dict__["lock"] = threading.Lock()


class KeepsWorks:
    def __init__(self, works: Works):
        self.works = works


def again(func):
    @functools.wraps(func)
    def call(*args):
        return func(*args)

    return call


class SetsDecorated:
    def __init__(self, message: str):
        self.message = message

    @again
    def start(self):
        self.lock = threading.Lock()


class AnswersAll:  # and so without end while it is unpickled
    def __init__(self, data: dict):
        self.data = data

    def __getattr__(self, name):
        return self.data[name]


class FilledIn:
    def __init__(self, message: str):
        self.message = message
        self.lock = None


class FilledInTold:
    def __init__(self, message: str):
        self.message = message
        self.works: Works | None = None


class Itself:
    def __init__(self, parent: Itself | None):
        self.parent = parent


class Fine(Exception):
    def __init__(self, note: Note):
        super().__init__("x")
        self.note = note


class Named(Exception):
    def __init__(
        self,
        untold: Untold,
        no_word: NoWord = None,
        any_thing: AnyThing = None,
        works: Works = None,
        later: SetsLater = None,
        inside: SetsInside = None,
        remembers: Remembers = None,
        keeps: KeepsWorks = None,
        itself: Itself = None,
        decorated: SetsDecorated = None,
        answers: AnswersAll = None,
        filled: FilledIn = None,
        told: FilledInTold = None,
    ):
        super().__init__("x")
        self.untold, self.no_word, self.any_thing = untold, no_word, any_thing
        self.works, self.later, self.inside = works, later, inside
        self.remembers, self.keeps, self.itself = remembers, keeps, itself
        self.decorated, self.answers = decorated, answers
        self.filled, self.told = filled, told


@dataclass
class Session:
    id: str
    size: int | None = None


@dataclass
class Stopped:
    session: Session
    lock: Any = None

    @property
    def again(self) -> Session:
        return self.session


@dataclass
class Payload:
    text: str

    def to_stopped(self) -> Stopped:
        return Stopped(Session(self.text))

    def untold(self):
        return Stopped(Session(self.text))


def load(model: type[T], data: dict) -> T:
    return model(**data)


class Client:
    async def stop(self, name: str) -> Stopped:
        return load(Payload, {"text": name}).to_stopped()


class _Data(Exception):
    def __init__(self, message: str, data: object = None):
        super().__init__(message)
        self.data = data


class Returned(_Data):
    pass


class Awaited(_Data):
    pass


class ByProperty(_Data):
    pass


class NotAwaited(_Data):
    pass


class NotTold(_Data):
    pass


class TwoValues(_Data):
    pass


class HasLock(_Data):
    pass


class Rebound(_Data):
    pass


class Generator(_Data):
    pass


class Changed(_Data):
    pass


class Line:
    def __init__(self, line: str):
        line = open(line)
        self.line = line

    def check(self):
        if self.line.fileno() < 0:
            raise Rebound("closed", data=self.line)


class Table:
    def rows(self) -> Iterable[str]:
        yield "a"

    @again
    def session(self) -> Session:
        return Session("a")


def rows(table: Table):
    found = table.rows()
    if found.gi_running:
        raise Generator("runs", data=found)


def changed(table: Table):
    found = table.session()
    if found.done():  # so the annotation is not what the decorator gives
        raise Changed("done", data=found)


def returned(name: str):
    result = load(Payload, {"text": name}).to_stopped()
    if result.session.id != name:
        raise Returned("other", data=result.session)
    if result.again.id != name:
        raise ByProperty("other", data=result.again)
    if result.lock.holder:
        raise HasLock("locked", data=result.lock)


def not_told(name: str):
    result = load(Payload, {"text": name}).untold()
    if result.session.id != name:
        raise NotTold("other", data=result.session)


def two_values(name: str, other):
    result = load(Payload, {"text": name}).to_stopped()
    if name:
        result = other
    if result.session.id != name:
        raise TwoValues("other", data=result.session)


class Service:
    def __init__(self, client: Client):
        self._client = client

    async def stop(self, name: str):
        result = await self._client.stop(name)
        if result.session.id != name:
            raise Awaited("other", data=result.session)

    async def forgets(self, name: str):
        result = self._client.stop(name)
        if result.session.id != name:
            raise NotAwaited("other", data=result.session)
