import threading
import time

if threading.current_thread() is not threading.main_thread():
    time.sleep(600)


class Waits(Exception):
    pass
