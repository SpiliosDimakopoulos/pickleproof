"""How a class is called decides whether it breaks. Nothing here imports pickleproof."""

import gc
import threading
import typing


class Keyword(Exception):
    """Breaks when `code` is passed by keyword, because then `args` is empty."""

    def __init__(self, code, **extra):
        self.code = code


class Direct(Keyword):
    pass


class LocalAlias(Keyword):
    pass


class ModuleAlias(Keyword):
    pass


class WithExtra(Keyword):
    pass


class OfAnother(Keyword):
    """Another object has something with this name."""


class Rebound(Keyword):
    pass


class InTests(Keyword):
    pass


class ReboundInModule(Keyword):
    pass


class InDefault(Keyword):
    pass


class Walrus(Keyword):
    pass


class ByModuleAlias(Keyword):
    pass


Alias = ByModuleAlias


class Order(Exception):
    def __init__(self, message, **extra):
        self.args = () if list(extra) == ["a", "z"] else (message,)


class ChangesList(Exception):
    def __init__(self, message, *, items=None):
        self.args = () if items == [1] else (message,)
        if items == []:
            items.append(1)
            raise ValueError("empty")


class Dots(Exception):
    def __init__(self, message, *, marker=None):
        self.args = () if marker is ... else (message,)


class Latin(Keyword):
    pass


class OnlySeven(Exception):
    """The package never passes 7, so it may not be blamed for what 7 does."""

    def __init__(self, code):
        if code == 7 and not self.args:
            self.lock = threading.Lock()
        self.args = (code,)


class WrongCall(Exception):
    def __init__(self, x, y):
        self.x = x


class SecondOnly(Exception):
    def __init__(self, x=0, y=0):
        if y and not x:
            self.lock = threading.Lock()


class NoHash(type):
    __hash__ = None


class Unhashable(Exception, metaclass=NoHash):
    def __init__(self, code):
        self.code = code


class BoolFails(Exception):
    def __bool__(self):
        raise SystemExit("no truth")


class WantsFileError(Exception):
    def __init__(self, error: typing.Union[FileNotFoundError, ValueError]):
        if not isinstance(error, (FileNotFoundError, ValueError)):
            raise TypeError(error)
        super().__init__(error)


gc.disable()  # so that the first `Copied` is still there when the classes are listed


def copied(cls):
    """Replaces the class with a copy, as attrs and dataclasses do for slots."""
    return type(cls)(cls.__name__, cls.__bases__, {"__module__": cls.__module__})


@copied
class Copied(Exception):
    pass
