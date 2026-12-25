"""Classes whose name leads to another class, or to nothing."""

import time

time.sleep(1)  # so that two threads of a parent meet in this import

from .errors import Public, fine, make  # noqa: E402

__all__ = ["Public", "fine", "make"]
