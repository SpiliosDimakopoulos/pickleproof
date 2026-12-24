"""Compare pickleproof with real process pools.

    python benchmark/run.py results.tsv PACKAGE...

Run it in an environment that has pickleproof and the packages. Every exception class that pickleproof
finds is raised in a ProcessPoolExecutor worker, and what arrives is compared with what was sent,
without using pickleproof's own comparison. Classes with a suggested fix are then raised again with
the fix applied. Only the code that makes up the constructor arguments is shared.
"""

import concurrent.futures as cf
import csv
import importlib
import json
import multiprocessing as mp
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections import Counter
from pathlib import Path

from pickleproof._build import build
from pickleproof._fix import apply

OUTCOMES = ["equal", "changed", "replaced", "breaks", "hangs"]
TIMEOUT = 60
CHUNK = 12
lock = threading.Lock()
patched = set()


def scan(package):
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder, "out.json")
        command = [sys.executable, "-m", "pickleproof", package, "--no-proof", "--json", str(out)]
        subprocess.run(command, stdout=subprocess.DEVNULL, check=False)
        result = json.loads(out.read_text("utf-8"))
    count = Counter(row["outcome"] for row in result["classes"])
    print(package, dict(count), result["error"] or "", f"{result['seconds']} s", flush=True)
    return result["classes"]


def locate(name):
    parts = name.split(".")
    for cut in range(len(parts) - 1, 0, -1):
        try:
            target = importlib.import_module(".".join(parts[:cut]))
            for part in parts[cut:]:
                target = getattr(target, part)
            return target
        except (ImportError, AttributeError):
            continue
    raise LookupError(name)


def plain(value, depth=0):
    """A comparable form of a value; objects without one count as their type."""
    if isinstance(value, (str, int, float, bytes, type(None))):
        return re.sub(r"0x[0-9a-fA-F]+", "0x", repr(value))
    if isinstance(value, (list, tuple)) and depth < 4:
        return [type(value).__name__, *(plain(v, depth + 1) for v in value)]
    if isinstance(value, dict) and depth < 4:
        return {str(k): plain(v, depth + 1) for k, v in value.items()}
    return f"<{type(value).__qualname__}>"


def describe(exc):
    fields = dict(getattr(exc, "__dict__", None) or {})
    for klass in type(exc).__mro__:
        for name, member in vars(klass).items():
            slot = type(member).__name__ in ("member_descriptor", "getset_descriptor")
            if slot and not name.startswith("__") and name != "characters_written":
                try:
                    fields.setdefault(name, getattr(exc, name))
                except Exception:
                    pass
    try:
        text = re.sub(r"0x[0-9a-fA-F]+", "0x", str(exc))
    except Exception as err:
        text = f"str failed: {type(err).__name__}"
    kind = f"{type(exc).__module__}.{type(exc).__qualname__}"
    return kind, text, {name: plain(value) for name, value in fields.items()}


def make(name, how):
    return next((exc for way, exc in build(locate(name)) if way == how), None)


def silence():
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.dup2(null, 2)


def describe_in_worker(name, how):
    try:
        exc = make(name, how)
    except BaseException:
        return None
    return exc and describe(exc)


def throw(name, how, fix_on, fix_kind):
    if fix_on:
        apply(locate(fix_on), fix_kind)
    raise make(name, how)


class Pool:
    """A pool with one worker, replaced after it breaks."""

    def __init__(self):
        self.pool = None

    def submit(self, *args):
        if self.pool is None:
            context = mp.get_context("spawn")
            self.pool = cf.ProcessPoolExecutor(1, mp_context=context, initializer=silence)
        return self.pool.submit(*args)

    def drop(self):
        if self.pool is not None:
            for process in list((self.pool._processes or {}).values()):
                process.kill()
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.pool = None


def trip(pool, name, how, fix_on=None, fix_kind="reduce"):
    """Raise the class in the worker; None if it cannot be built this way."""
    try:
        sent = pool.submit(describe_in_worker, name, how).result(240)
    except BaseException:
        pool.drop()
        return None
    if sent is None:
        return None
    future = pool.submit(throw, name, how, fix_on, fix_kind)
    try:
        future.result(TIMEOUT)
        return None
    except cf.process.BrokenProcessPool:
        outcome = "breaks"
    except BaseException as err:
        if isinstance(err, cf.TimeoutError) and not future.done():
            outcome = "hangs"
        else:
            got = describe(err)
            outcome = "equal" if got == sent else "changed" if got[0] == sent[0] else "replaced"
    if outcome not in ("breaks", "hangs"):
        try:
            pool.submit(abs, -1).result(TIMEOUT)
        except BaseException:
            outcome = "breaks"
    if outcome in ("breaks", "hangs") or fix_on:
        pool.drop()
    return outcome


def worst_trip(pool, name, *fix):
    found = [trip(pool, name, how, *fix) for how in ("required", "optional")]
    return max(filter(None, found), key=OUTCOMES.index, default="not built")


def run_chunk(rows):
    # Two threads importing one package at once can see it half initialised.
    with lock:
        for row in rows:
            try:
                locate(row["cls"])
            except Exception:
                pass
    pool = Pool()
    for row in rows:
        row["real pool"] = worst_trip(pool, row["cls"])
    for row in rows:
        fix_on, kind = row.get("fix_on"), row.get("fix_kind") or "reduce"
        if not fix_on or row["outcome"] not in ("crash", "unsendable"):
            continue
        with lock:  # the parent assigns to the exception too, so it needs this fix as well
            if kind == "setattr" and fix_on not in patched:
                patched.add(fix_on)
                apply(locate(fix_on), kind)
        row["with fix"] = worst_trip(pool, row["cls"], fix_on, kind)
    pool.drop()
    return rows


def main():
    target, packages = sys.argv[1], sys.argv[2:]
    chunks = []
    for package in packages:
        rows = scan(package)
        chunks += [rows[i : i + CHUNK] for i in range(0, len(rows), CHUNK)]
    with cf.ThreadPoolExecutor(os.cpu_count() or 1) as threads:
        rows = [row for chunk in threads.map(run_chunk, chunks) for row in chunk]
    with open(target, "w", encoding="utf-8", newline="") as file:
        columns = ["cls", "outcome", "real pool", "with fix"]
        writer = csv.DictWriter(
            file, columns, extrasaction="ignore", restval="", delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    for pair, number in sorted(Counter((r["outcome"], r["real pool"]) for r in rows).items()):
        print(f"{pair[0]:12} {pair[1]:10} {number}")
    sys.stdout.flush()
    os._exit(0)  # some packages leave threads behind


if __name__ == "__main__":
    main()
