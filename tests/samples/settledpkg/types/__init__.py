"""Needs a library that is not installed, so nothing in here is loaded."""

import a_library_that_nobody_has  # noqa: F401

from ._told import Handle as Handle
from .kinds import Color as Color, Kind as Kind, Size as Size

Mixed = Handle

if __debug__:
    from .kinds import Kind as Mixed
