"""Raises exceptions in a real process pool and records what the parent gets."""

from __future__ import annotations

import concurrent.futures as cf
import importlib
import json
import multiprocessing as mp
import os
import sys
import threading
import time

_ONCE = 60
_importing = threading.Lock()
_stuck: set = set()  # modules whose import here did not end


def find_class(key: str, module: str):
    """`key` is module.qualname, and the qualname may have dots of its own."""
    try:
        target = importlib.import_module(module)
    except Exception:
        if module not in sys.modules:
            raise
        target = sys.modules[module]  # it loaded, only its package failed after that
    return _inside(target, key, module)


def _inside(target, key: str, module: str):
    for part in key[len(module) + 1 :].split("."):
        target = getattr(target, part)
    return target


def prepare(key: str, module: str, fix_on: tuple | None) -> None:
    """Pool initializer. Imports the class, so that a slow import does not look like a hang."""
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.dup2(null, 2)
    find_class(key, module)
    if fix_on:
        from ._fix import apply

        apply(find_class(*fix_on))


def throw(key: str, module: str, how: str) -> None:
    from ._fix import instance

    raise instance(find_class(key, module), how)


def _import_alone(module: str) -> None:
    """Import it here before a pool does. Two threads in one import can get half a module."""

    def load() -> None:
        try:
            importlib.import_module(module)
        except BaseException:
            pass  # the pool will meet the same

    with _importing:
        if module not in _stuck:
            thread = threading.Thread(target=load, daemon=True)
            thread.start()
            thread.join(_ONCE)  # some modules hang outside the main thread
            if thread.is_alive():
                _stuck.add(module)


def _is(err: BaseException, key: str, module: str) -> bool:
    """By its exact class. The name of a class that is not found by its name says nothing."""
    if f"{type(err).__module__}.{type(err).__qualname__}" == key:
        return True
    try:
        # Not `find_class`: it would wait for an import that hangs.
        return module in sys.modules and type(err) is _inside(sys.modules[module], key, module)
    except Exception:
        return False


def _kill(pool: cf.ProcessPoolExecutor) -> None:
    for process in list((getattr(pool, "_processes", None) or {}).values()):
        process.kill()
    pool.shutdown(wait=False, cancel_futures=True)


def in_executor(key: str, module: str, how: str, fix_on: tuple | None = None) -> str:
    pool = cf.ProcessPoolExecutor(
        1, mp_context=mp.get_context("spawn"), initializer=prepare, initargs=(key, module, fix_on)
    )
    try:
        try:
            pool.submit(abs, -1).result(180)
        except BaseException as err:
            return f"not proven: the worker did not start ({type(err).__name__})"
        try:
            pool.submit(throw, key, module, how).result(_ONCE)
            return "is dropped: the caller gets None"
        except BaseException as err:
            if not _is(err, key, module):  # a package may have a subclass of these two
                if type(err) is cf.process.BrokenProcessPool:
                    return "breaks the pool"
                if type(err) in (cf.TimeoutError, TimeoutError):
                    return "hangs"
                return f"arrives as {type(err).__name__}"
        try:
            pool.submit(abs, -1).result(_ONCE)
        except BaseException:
            return "breaks the pool"
        return "arrives"
    finally:
        _kill(pool)


def in_mp_pool(key: str, module: str, how: str, wait: float = 12) -> str:
    pool = mp.get_context("spawn").Pool(1, prepare, (key, module, None))
    try:
        pool.apply_async(abs, (-1,)).get(180)
        try:
            pool.apply_async(throw, (key, module, how)).get(wait)
        except mp.TimeoutError:
            return f"hangs (no answer in {wait:.0f} s)"
        except BaseException as err:
            return f"arrives as {type(err).__name__}"
        return "not proven: nothing was raised"
    finally:
        for process in pool._pool:
            process.kill()
        threading.Thread(
            target=pool.terminate, daemon=True
        ).start()  # stops it starting new workers


def main() -> None:
    options = json.loads(sys.stdin.read())
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.dup2(null, 2)

    def one(job: dict) -> dict:
        name = job.get("found_as") or job["cls"]
        args = name, job["module"], job["how"]
        started = time.monotonic()
        if job.get("behind"):  # pickle would import it here, and take the failure for its own
            try:
                find_class(name, job["module"])
            except BaseException as err:
                return {"cls": job["cls"], "proof": f"not proven: {type(err).__name__} on import"}
        _import_alone(job["module"])
        found = {"cls": job["cls"], "proof": in_executor(*args)}
        if options.get("mp_pool"):
            found["mp_pool"] = in_mp_pool(*args)
        found["seconds"] = round(time.monotonic() - started, 1)
        return found

    with cf.ThreadPoolExecutor(options.get("jobs") or 3) as threads:
        for done in cf.as_completed([threads.submit(one, job) for job in options["classes"]]):
            out.write(json.dumps(done.result()) + "\n")
            out.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
