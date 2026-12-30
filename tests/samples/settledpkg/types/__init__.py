"""Needs a library that is not installed, so nothing in here is loaded."""

import a_library_that_nobody_has  # noqa: F401

from ._told import Handle as Handle
from .fakes import Faked as Faked
from .kinds import (
    Aliased as Aliased,
    Color as Color,
    Kind as Kind,
    Size as Size,
    Starred as Starred,
)
from .inside import Inside as Inside
from .stars import *  # noqa: F403

Mixed = Handle

if __debug__:
    from .kinds import Kind as Mixed
