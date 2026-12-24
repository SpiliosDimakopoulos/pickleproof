from lazypkg.conf import settings


class Coded(Exception):
    def __init__(self, code):
        super().__init__("failed")


def fail():
    settings.log(code=1)
    raise Coded(code=1)
