"""Child process: imports modules outside the main thread, as a process pool does when it unpickles.

With `thread` false it imports them in the main thread, to compare.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import threading
import warnings


def why_not(module: str) -> str:
    """Why the module cannot be imported here, or an empty string."""
    try:
        importlib.import_module(module)
    except BaseException as err:
        try:
            return f"{type(err).__name__}: {err}"[:200]
        except BaseException:  # its own `__str__` fails
            return type(err).__name__
    return ""


def main() -> None:
    options = json.load(sys.stdin)
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.dup2(null, 2)
    warnings.simplefilter("ignore")

    def say(**event) -> None:
        out.write(json.dumps(event) + "\n")
        out.flush()

    def load(module: str) -> None:
        why = why_not(module)
        if why:
            say(event="failed", module=module, why=why)

    for module in options["modules"]:
        say(event="import", module=module)
        if options["thread"]:
            thread = threading.Thread(target=load, args=(module,))
            thread.start()
            thread.join()
        else:
            load(module)
    say(event="done")
    out.flush()
    os._exit(0)  # do not wait for threads the package started


if __name__ == "__main__":
    main()
