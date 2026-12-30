import enum


class Inside(enum.Enum):
    pass


with open(__file__):
    from .stars import *  # noqa: F403
