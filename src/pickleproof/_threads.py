"""Child process: imports modules outside the main thread, as a process pool does when it unpickles."""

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
        return f"{type(err).__name__}: {err}"[:200]
    return ""


def main() -> None:
    options = json.loads(sys.argv[1])
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.dup2(null, 2)
    warnings.simplefilter("ignore")

    def say(**event) -> None:
        out.write(json.dumps(event) + "\n")
        out.flush()

    refused: dict = {}
    for module in options["modules"]:
        say(event="import", module=module)
        thread = threading.Thread(target=lambda name=module: refused.update({name: why_not(name)}))
        thread.start()
        thread.join()
    # Only now: what the main thread has imported would be there for the threads as well.
    for module, why in refused.items():
        if why:
            say(event="again", module=module)
            if not why_not(module):
                say(event="refused", module=module, why=why)
    say(event="done")
    out.flush()
    os._exit(0)  # do not wait for threads the package started


if __name__ == "__main__":
    main()
