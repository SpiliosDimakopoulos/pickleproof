import enum as values
import sys
from enum import IntEnum

if sys.version_info >= (3, 9):
    from ._compat import TextEnum


class Kind(TextEnum):
    Server = "server"


class Color(IntEnum):
    RED = 1


class Size(int):
    pass


class Aliased(values.Enum):
    ONE = 1


class Starred(IntEnum):
    ONE = 1
