"""Nothing in the package imports this folder, which has no __init__.py."""


class Aside(Exception):
    def __init__(self, a, b):
        super().__init__(a)
