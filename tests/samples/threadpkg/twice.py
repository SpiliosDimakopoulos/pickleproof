import codecs
import threading

# Leaves something behind before it refuses, so a second import in the same process fails everywhere.
if hasattr(codecs, "threadpkg_was_here"):
    raise ValueError("registered twice")
codecs.threadpkg_was_here = True
if threading.current_thread() is not threading.main_thread():
    raise RuntimeError("must be initialized from the main thread")


class Twice(Exception):
    pass
