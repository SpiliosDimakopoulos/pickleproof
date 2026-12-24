"""How a class is called decides whether it breaks. Nothing here imports pickleproof."""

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
