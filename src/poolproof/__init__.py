"""Find exceptions that break a process pool when a worker raises them."""

from ._check import Result, check

__all__ = ["Result", "check"]
