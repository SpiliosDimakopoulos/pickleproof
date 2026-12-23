import time


class HangsWithFix(Exception):
    def __init__(self, message, *, code):
        super().__init__(message)
        if type(self).__reduce__ is not BaseException.__reduce__:
            time.sleep(60)
