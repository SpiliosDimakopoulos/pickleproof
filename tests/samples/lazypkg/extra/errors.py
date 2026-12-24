class LeftBehind(Exception):
    """Loaded before the import of its package failed."""

    def __init__(self, code, reason):
        super().__init__(reason)


class Whole(Exception):
    """Loaded like the other, and fine."""
