class Lazy:
    """Like the settings of Django: anything asked of it loads it, `isinstance` too."""

    @property
    def __class__(self):
        raise RuntimeError("not configured")


settings = Lazy()
