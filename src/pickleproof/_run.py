"""Runs the audit and the real pools in child processes, with time limits."""

from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _spawn(module: str, *args: str, stdin=subprocess.DEVNULL, cwd=None):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    # The child runs in an empty folder. It imports what `python -m` would import here.
    paths = [os.path.abspath(p or ".") for p in sys.path if p != ""]
    env["PYTHONPATH"] = os.pathsep.join([os.getcwd(), *paths])
    return subprocess.Popen(
        [sys.executable, "-m", module, *args],
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=cwd,
        creationflags=NO_WINDOW,
        start_new_session=os.name != "nt",
    )


def _kill(process) -> None:
    """Kill the child and everything it started."""
    if os.name == "nt":
        if process.poll() is None:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                capture_output=True,
                creationflags=NO_WINDOW,
            )
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    process.kill()
    process.wait()


_GROWS = 2 << 30  # bytes that a child may take between two of its lines


def _memory(pid: int) -> int:
    """The bytes a process uses, 0 where there is no /proc."""
    try:
        with open(f"/proc/{pid}/statm") as file:
            return int(file.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError, AttributeError):
        return 0


def _lines(process, silence: float, deadline: float, stop=None):
    """Yield the child's JSON lines until it ends, goes silent, eats memory, runs out of time or `stop`."""
    lines: queue.Queue = queue.Queue()

    def read():
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=read, daemon=True).start()
    heard, before = time.monotonic(), _memory(process.pid)
    late = None  # how many lines are left to read once the time is up
    while True:
        if stop and stop.is_set():
            return
        if late is None and time.monotonic() >= deadline:
            late = lines.qsize()  # what it has said already, and it may go on without end
        left = min(heard + silence, deadline) - time.monotonic()
        try:
            if late is None:
                line = lines.get(timeout=max(0.1, min(0.5, left)))
            elif late:
                late, line = late - 1, lines.get_nowait()
            else:
                return
        except queue.Empty:
            if left <= 0.5 or _memory(process.pid) - before > _GROWS:
                return
            continue
        if line is None:
            return
        try:
            yield json.loads(line)
        except ValueError:
            pass
        heard, before = time.monotonic(), _memory(process.pid)


def audit(name: str, timeout: float = 240, silence: float = 60) -> dict:
    """Import `name` in a child process and check its exception classes.

    If a module or class hangs or kills the child, it starts again without it.
    """
    started = time.monotonic()
    deadline = started + timeout
    skip: list = []
    skip_fix: list = []
    while True:
        rows, failed, modules, last, done, cut, fatal = {}, {}, 0, None, False, None, None
        path, fixing, calls_cut, left_out, read = None, False, None, {}, False
        left = max(5.0, deadline - time.monotonic())
        options = {"name": name, "skip": skip, "skip_fix": skip_fix}
        options["import_budget"] = left * 0.6
        folder = tempfile.mkdtemp()
        child = _spawn("pickleproof._audit", json.dumps(options), cwd=folder)
        for event in _lines(child, silence, deadline):
            kind = event.pop("event")
            if kind == "import":
                modules, last = modules + 1, event["module"]
            elif kind == "imported":
                last, read = None, True  # what comes next is no fault of the last module
            elif kind == "found":
                path = event["path"]
            elif kind == "failed":
                failed[event["module"]] = event["why"]
            elif kind == "check":
                last = event["cls"]
            elif kind == "try fix":
                last, fixing = event["cls"], True
            elif kind == "class":
                rows[event["cls"]] = event
            elif kind == "fix":
                rows[event.pop("cls")].update(event)
            elif kind == "inside":
                rows[event.pop("cls")].update(event)
            elif kind == "left out":
                left_out[event["module"]] = event.get(
                    "why", "a test, an example or a vendored copy"
                )
            elif kind == "cut":
                cut = event["module"]
            elif kind == "calls cut":
                calls_cut = event["module"]
            elif kind == "fatal":
                fatal = event["why"]
            elif kind == "done":
                done = True
        _kill(child)
        shutil.rmtree(folder, ignore_errors=True)
        if (
            done
            or fatal
            or len(skip) + len(skip_fix) >= 5
            or last is None
            or time.monotonic() >= deadline
            or last == name
        ):
            break
        (skip_fix if fixing else skip).append(last)
    if not done and not fatal:
        fatal = "the child process did not start"
        if last or read:
            where = last or "the package's own calls"
            fatal = f"stopped at {where} after {time.monotonic() - started:.0f} s"
    return {
        "package": name,
        "path": path,
        "modules": modules,
        "failed_imports": failed,
        "left_out": left_out,
        "import_cut_at": cut,
        "calls_cut_at": calls_cut,
        "error": fatal,
        "seconds": round(time.monotonic() - started, 1),
        "classes": list(rows.values()),
    }


def prove(classes: list, jobs: int = 3, mp_pool: bool = False, timeout: float = 600) -> dict:
    """Raise each class in a real pool; returns the results by class name."""
    if not classes:
        return {}
    todo = [
        {
            "cls": c["cls"],
            "found_as": c.get("found_as"),
            "module": (c.get("at") or [c.get("module")])[0] or c["cls"].rpartition(".")[0],
            "how": c["how"],
            "behind": bool(c.get("behind")),
        }
        for c in classes
    ]
    child = _spawn("pickleproof._prove", stdin=subprocess.PIPE)
    child.stdin.write(json.dumps({"classes": todo, "jobs": jobs, "mp_pool": mp_pool}))
    child.stdin.close()
    deadline = time.monotonic() + timeout
    found = {row["cls"]: row for row in _lines(child, timeout, deadline)}
    _kill(child)
    return found


def _refused(modules: list, thread: bool, silence: float, deadline: float, stop) -> tuple:
    """Import them in a new child: {module: why it failed}, and the one it stopped at or None."""
    failed, last, done = {}, modules[0], False
    folder = tempfile.mkdtemp()
    child = _spawn("pickleproof._threads", stdin=subprocess.PIPE, cwd=folder)

    def write():
        try:
            child.stdin.write(json.dumps({"modules": modules, "thread": thread}))
            child.stdin.close()
        except OSError:
            pass  # it has died, and says nothing below

    # A long list waits until the child reads it, and one that hangs at its start never does.
    threading.Thread(target=write, daemon=True).start()
    for event in _lines(child, silence, deadline, stop):
        if event["event"] == "import":
            last = event["module"]
        elif event["event"] == "failed":
            failed[event["module"]] = event["why"]
        else:
            done = True
    _kill(child)
    shutil.rmtree(folder, ignore_errors=True)
    return failed, None if done else last


def only_in_main(modules: list, timeout: float = 240, silence: float = 60, stop=None) -> tuple:
    """The modules that only the main thread can import, {module: why}, and the first not tried.

    All of them have been imported in a main thread before. One that hangs in another thread counts too.
    The event `stop` ends it early.
    """
    deadline = time.monotonic() + timeout
    refused, hung, todo, cut = {}, {}, list(modules), None
    while todo:
        failed, last = _refused(todo, True, silence, deadline, stop)
        refused.update(failed)
        if last is None:
            break
        if len(hung) >= 3 or time.monotonic() >= deadline or (stop and stop.is_set()):
            cut = last
            break
        hung[last] = "hung, took the memory or killed the interpreter"
        todo = todo[todo.index(last) + 1 :]
    if refused and not (stop and stop.is_set()):
        # What fails in the main thread as well has another reason. A new process, because a module that
        # fails can leave something behind.
        # It gets some seconds even when the time is up, or what was found would be lost.
        deadline = max(deadline, time.monotonic() + 10)
        failed, last = _refused(list(refused), False, silence, deadline, stop)
        order = list(refused)
        not_compared = order[order.index(last) :] if last else []
        for module in {*failed, *not_compared}:
            del refused[module]
        cut = last or cut  # the earlier of the two
    return {**refused, **hung}, cut
