"""Find exceptions that break a process pool when a worker raises them."""

__all__ = ["Result", "check"]


def __getattr__(name):
    """Loaded when asked for: pytest imports this package in every run, also with the plugin off."""
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from . import _check

    return getattr(_check, name)


def __dir__():
    return sorted({*globals(), *__all__})
