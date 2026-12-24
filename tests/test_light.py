import sys

import pytest

from pickleproof._check import check, state
from pickleproof._light import light


class Slotted(Exception):
    __slots__ = ("code", "unset")


class Careful(OSError):
    """None of its own code may run when it is copied."""

    def __new__(cls, *args, **kwargs):
        cls.touched = False
        return super().__new__(cls, *args)

    def __init__(self, path, extra):
        super().__init__(2, "gone", path)
        self.extra = extra

    def __setattr__(self, name, value):
        type(self).touched = True
        super().__setattr__(name, value)

    def __getattribute__(self, name):
        if name != "__class__":
            type(self).touched = True
        return super().__getattribute__(name)


def fail(kind, *args):
    try:
        raise kind(*args)
    except kind as error:
        return error


def decode():
    try:
        b"\xff".decode("ascii")
    except ValueError as error:
        return error


def wrong_syntax():
    try:
        compile("a b", "file", "exec")
    except SyntaxError as error:
        return error


def slotted():
    error = fail(Slotted, "x")
    error.code = 7
    return error


MADE = {
    "plain": lambda: fail(ValueError, "x", 7),
    "file": lambda: fail(FileNotFoundError, 2, "gone", "a", 5, "b"),
    "decode": decode,
    "syntax": wrong_syntax,
    "exit": lambda: fail(SystemExit, 3),
    "import": lambda: ImportError("x", name="a", path="b"),
    "slots": slotted,
    "own": lambda: fail(Careful, "a", [1]),
}


@pytest.mark.parametrize("name", MADE)
def test_the_copy_has_the_same_data_and_no_traceback(name):
    error = MADE[name]()
    copy = light(error)
    assert type(copy) is type(error) and copy is not error
    assert str(copy) == str(error) and state(copy) == state(error)
    assert copy.__traceback__ is None and copy.__context__ is None
    assert check(copy) == check(error)


def test_no_code_of_the_class_runs():
    error = fail(Careful, "a", [1])
    Careful.touched = False
    copy = light(error)
    assert not Careful.touched
    assert copy.extra is error.extra


def test_exceptions_inside_are_copied_too():
    error = fail(ValueError, fail(KeyError, "k"))
    error.reason, error.me = fail(OSError, 2, "gone"), error
    error.__cause__ = error.reason
    copy = light(error)
    assert copy.me is copy and copy.__cause__ is copy.reason
    assert copy.reason.__traceback__ is None and copy.args[0].__traceback__ is None
    assert str(copy.reason) == str(error.reason)


def test_what_cannot_be_copied_is_left_alone():
    class Counts(Exception):
        def __del__(self):
            pass

    assert light(Counts()) is None
    if sys.version_info >= (3, 11):
        assert light(ExceptionGroup("x", [ValueError()])) is None  # noqa: F821
