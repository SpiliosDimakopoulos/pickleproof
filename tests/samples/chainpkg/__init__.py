class OpError(Exception):
    """Follows the operations that made this one, as tensorboard does."""

    def __init__(self, node_def, op, message):
        super().__init__(message)
        self.op = op

    def __str__(self):
        lines, op = [], self.op
        while op is not None:
            lines.append(f"caused by {op.name}")
            op = op._original_op
        return "\n".join(lines)


class LastPage(Exception):
    """The invented object says that there is more, each time it is asked."""

    def __init__(self, reader, message):
        super().__init__(message)
        self.pages = []
        while reader.has_more:
            self.pages.append(reader.page())


class Fine(Exception):
    pass


class Named(Exception):
    """One of its arguments is called cls."""

    def __init__(self, message, *, cls):
        super().__init__(message)
