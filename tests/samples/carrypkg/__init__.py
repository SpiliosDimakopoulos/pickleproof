"""Exceptions that keep something. The comment says what shows it, or why it is harmless."""

from __future__ import annotations

import dataclasses
import typing

if typing.TYPE_CHECKING:
    import elsewhere
    from somewhere import Request


class Node:
    def __init__(self, host):
        self.host = host

    def fail(self):
        raise FromSelf("x", self)

    def run(self, command):
        try:
            command()
        except SetOutside as error:
            error.connection = self
            error.note = f"on {self.host}"
            raise

    def later(self):
        error = SetLater("x")
        error.node = self
        raise error


@dataclasses.dataclass
class Point:
    x: int
    y: float | None = None


class Annotated(Exception):  # the annotation
    def __init__(self, message: str, node: Node = None):
        super().__init__(message)
        self.node = node


class OnlyForTyping(Exception):  # an annotation that cannot be evaluated
    def __init__(self, message: str, request: Request | None = None):
        super().__init__(message)
        self.request = request


class Used(Exception):  # what is read from it
    def __init__(self, response):
        super().__init__(response)
        self.status = response.status_code


class FromSelf(Exception):  # a call that passes `self`
    def __init__(self, message, owner):
        super().__init__(message, owner)


class WithCallback(Exception):  # a call that passes a lambda
    def __init__(self, message, retry=None):
        super().__init__(message)
        self.retry = retry


class SetOutside(Exception):  # set where it is caught
    pass


class SetLater(Exception):  # set where it is raised
    pass


class NoInit(Exception):  # everything stays in args
    pass


class Plain(Exception):
    def __init__(self, message: str, code: int | None = None, where: list[Point] = ()):
        super().__init__(message)
        self.code, self.where = code, where


class NotKept(Exception):
    def __init__(self, node: Node = None):
        super().__init__("it is gone")
        self.known = node is not None


class PlainCalls(Exception):  # unannotated, but the calls show it
    def __init__(self, message, name=None):
        super().__init__(message)
        self.name = name


class NoEvidence(Exception):  # nothing shows what it is; said in the JSON only
    def __init__(self, thing):
        super().__init__("x")
        self.thing = thing


class LeftOut(Exception):  # annotated, but no call of the package passes it
    def __init__(self, message: str, node: Node | None = None):
        super().__init__(message)
        self.node = node


class PassedOn(LeftOut):  # one call cannot be read, so the annotation counts
    pass


class Loose(Exception):  # kept from **kwargs under another name than the parameter has
    def __init__(self, *args, **kwargs):
        self.op = kwargs.pop("op", None)
        kwargs.pop("gone", None)
        super().__init__(*args, **kwargs)


class Cancelled(Exception):  # a call passes an exception that keeps a node itself
    pass


class Caught(Exception):  # the same, by the `except` clause around the call
    def __init__(self, message, inner=None):
        super().__init__(message)
        self.inner = inner


class Twice(Exception):  # holds one that holds one
    def __init__(self, inner: Cancelled):
        super().__init__("x")
        self.inner = inner


class NodeError(Exception):
    def __init__(self, node: Node):
        super().__init__(node)


class ByName(Exception):  # an annotation that cannot be evaluated, but the name is known
    def __init__(self, inner: elsewhere.NodeError):
        super().__init__("x")
        self.inner = inner


class SetInHandler(Exception):
    pass


class HoldsFine(Exception):  # an exception that travels
    def __init__(self, inner: Plain):
        super().__init__("x")
        self.inner = inner


class SaysText(Exception):  # the annotation is wrong: a call passes an exception
    def __init__(self, message: str):
        super().__init__(message)


def recover(error: Annotated):
    if error.args:
        raise SaysText(error)
    raise Cancelled(error)


def handle(command):
    try:
        command()
    except ValueError as err:
        raise HoldsFine(err)
    except (KeyError, Annotated) as err:
        new = SetInHandler("x")
        new.first = err
        raise Caught("x", err) from new


def leave_out(options):
    if options:
        raise PassedOn("x", **options)
    if options is None:
        raise PassedOn("x")
    raise LeftOut("x")


def fail(names, node):
    if names is node:
        raise Loose("x", op=Node("a"), gone=Node("b"))
    if names:
        raise PlainCalls("no %s" % names, ", ".join(names))
    if node:
        raise WithCallback("x", lambda: node)
    raise NoInit("x", Node("a"))
