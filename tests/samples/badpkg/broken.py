import badpkg


class LeftBehind(Exception):
    def __init__(self, a, b):
        super().__init__(a)


badpkg.kept = LeftBehind  # as with an optional dependency that is missing
raise ImportError("needs something else")
