import threading

if threading.current_thread() is not threading.main_thread():
    raise RuntimeError("must be initialized from the main thread")


class Refused(Exception):
    pass
