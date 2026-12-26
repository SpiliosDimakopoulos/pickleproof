"""Find the exceptions of a package that break a process pool."""

from __future__ import annotations

import argparse
import json
import re
import sys
import textwrap
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
from pathlib import Path

from . import _run
from ._fix import IMMUTABLE_SNIPPET, SNIPPET

FAULTS = ("crash", "unsendable", "replaced")
TITLES = {
    "crash": "Crash: ProcessPoolExecutor breaks and multiprocessing.Pool may hang",
    "unsendable": "Cannot be sent: a pickling error arrives instead",
    "replaced": "Arrives as another class: an `except` for it in the parent does not catch it",
    "changed": "Changed (warning): the message or some data is lost or different",
}


def read_baseline(path) -> set:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return {line.strip() for line in lines if line.strip() and not line.startswith("#")}


def write_baseline(path, keys) -> None:
    text = "# Known failures of pickleproof. Delete a line once its class is fixed.\n"
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    text += "".join(f"{key}\n" for key in sorted(keys))
    # The same bytes on Windows; write_text has `newline` only from Python 3.10 on.
    with open(path, "w", encoding="utf-8", newline="\n") as file:
        file.write(text)


def _representatives(rows: list) -> list:
    """One class for each error and class to fix."""
    seen = {}
    for row in rows:
        seen.setdefault((row.get("fix_on"), row["outcome"], row["error"]), row)
    return list(seen.values())


def _count(number: int, noun: str, ending: str = "s") -> str:
    return f"{number} {noun}{'' if number == 1 else ending}"


def _what(row: dict) -> str:
    if row["outcome"] == "changed":
        text = "differs: " + ", ".join(row["changes"][:6])
    else:
        text = f"{row['error_type']}: {row['error']}"
    if row["how"] == "optional":
        return text + " (seen with the optional arguments filled)"
    if row["how"].startswith("called"):
        return f"{text} (seen when {row['how']}, as in the package's own code)"
    return text


def _print_list(title: str, lines: list, limit: int | None) -> None:
    if not lines:
        return
    print(f"\n{title}")
    for line in lines[:limit]:
        print(f"  {line}")
    if limit and len(lines) > limit:
        print(f"  ... and {len(lines) - limit} more (--all)")


def _other_name(row: dict) -> str:
    if row.get("calls_itself"):
        return f" (it calls itself {row['calls_itself']})"
    return f" (found as {row['found_as']})" if row.get("found_as") else ""


def _print_findings(outcome: str, rows: list, limit: int | None) -> None:
    if not rows:
        return
    print(f"\n{TITLES[outcome]}")
    groups = defaultdict(list)
    for row in rows[:limit]:
        groups[_what(row)].append(row)
    for what, same in groups.items():
        for row in same:
            print(f"  {row['cls']}{_other_name(row)}")
        print(f"      {what}")
        for row in same:
            if not row.get("proof"):
                continue
            which = "" if len(same) == 1 else f", {row['cls'].rpartition('.')[2]}"
            print(f"      in a real pool{which}: {row['proof']}")
            if row.get("mp_pool"):
                print(f"      in multiprocessing.Pool{which}: {row['mp_pool']}")
    if limit and len(rows) > limit:
        print(f"  ... and {len(rows) - limit} more (--all)")


def _print_fixes(rows: list, new: str) -> None:
    fixable = [row for row in rows if row.get("fix_on")]
    if fixable:
        print("\nSuggested fix, tried on each class counted here:")
        for target, number in sorted(Counter(row["fix_on"] for row in fixable).items()):
            print(f"  on {target}: fixes {_count(number, new + 'class', 'es')}")
    for kind, snippet in ((None, SNIPPET), ("setattr", IMMUTABLE_SNIPPET)):
        targets = sorted(row["fix_on"] for row in fixable if row.get("fix_kind") == kind)
        if targets:
            code = snippet.format(name=targets[0].rpartition(".")[2])
            print("\n" + textwrap.indent(code, "    "))
    unfixed = [
        f"{row['cls']}: {row.get('why', 'not tried')}" for row in rows if not row.get("fix_on")
    ]
    _print_list("No fix found:", unfixed, None)


def missing(result: dict) -> tuple:
    """Libraries the package wanted and did not find: {library: extra or None}, and its distribution."""
    wanted: dict = {}
    builtin = getattr(sys, "stdlib_module_names", ())  # fcntl on Windows: nothing to install
    for module, why in result["failed_imports"].items():
        found = re.match(r"ModuleNotFoundError: No module named '([^'.]+)'", why)
        if found and found[1] not in builtin:
            wanted.setdefault(found[1], module)
    if not wanted:  # the search below reads every installed distribution
        return {}, None
    try:
        # Python 3.9 cannot tell which distribution holds a package; most have the same name.
        holders = getattr(metadata, "packages_distributions", dict)()
        top = result["package"].partition(".")[0]
        dist = metadata.distribution(sorted(set(holders.get(top, [top])))[0])
        name, requires = dist.metadata["Name"], dist.requires or []
    except Exception:
        return dict.fromkeys(wanted), None
    extras = defaultdict(set)
    for line in requires:
        library = re.match(r"[\w.-]+", line)
        for extra in re.findall(r"extra\s*==\s*['\"]([^'\"]+)", line) if library else ():
            extras[extra].add(re.sub(r"[-_.]+", "-", library[0]).lower())
    chosen = {}
    for library, module in wanted.items():
        having = [e for e, inside in extras.items() if library.replace("_", "-").lower() in inside]
        # The extra named like the module, or else the smallest.
        having.sort(key=lambda e: (e not in module.split("."), len(extras[e]), e))
        chosen[library] = having[0] if having else None
    return chosen, name


def _print_missing(result: dict) -> None:
    libraries, name = missing(result)
    extras = sorted({extra for extra in libraries.values() if extra})
    if extras:
        print(
            f'\nTo check more, install what is optional: pip install "{name}[{",".join(extras)}]"'
        )
    others = sorted(library for library, extra in libraries.items() if not extra)
    if others:
        print(f"\nLibraries that are not installed: {', '.join(others)}")


def report(result: dict, known: set, show_all: bool) -> list:
    """Print the findings and return the new faults."""
    if result["error"] and not result["classes"]:
        print(f"{result['package']}: {result['error']}")
        return []
    rows = defaultdict(list)
    for row in result["classes"]:
        rows[row["outcome"]].append(row)
    failed = [f"{module}: {why}" for module, why in result["failed_imports"].items()]
    print(
        f"{result['package']}: {_count(len(result['classes']), 'exception class', 'es')}. "
        f"{len(rows['ok'])} fine, {len(rows['depends'])} depend on what they carry, "
        f"{len(rows['crash'])} crash, "
        f"{len(rows['unsendable'])} cannot be sent, "
        f"{len(rows['replaced'])} arrive as another class, {len(rows['changed'])} changed, "
        f"{len(rows['not checked'])} not checked."
    )
    print(
        f"{_count(result['modules'], 'module')} imported from {result['path']}, "
        f"{len(failed)} failed. {result['seconds']} s."
    )
    if result["error"]:
        print(f"Incomplete: {result['error']}")
    if result["import_cut_at"]:
        print(f"Incomplete: out of time for imports at {result['import_cut_at']}; raise --timeout")
    if result["calls_cut_at"]:
        print(f"Not all of the package's own calls were read, first at {result['calls_cut_at']}")
    faults = [row for outcome in FAULTS for row in rows[outcome]]
    new = [row for row in faults if row["key"] not in known]
    if len(new) < len(faults):
        print(f"{len(faults) - len(new)} known from the baseline, not shown.")

    for outcome in FAULTS:
        _print_findings(outcome, [row for row in new if row["outcome"] == outcome], None)
    _print_findings("changed", rows["changed"], None if show_all else 10)
    _print_list(
        "Depends on what it carries (warning): fine with made-up arguments, but it keeps an object "
        "that may not pickle",
        [
            f"{row['cls']}: " + "; ".join(f"{k} ({why})" for k, why in row["carries"].items())
            for row in result["classes"]
            if row.get("carries")
        ],
        None if show_all else 10,
    )
    unsure = [row for row in result["classes"] if row["outcome"] == "ok" and row.get("unsure")]
    if unsure and show_all:
        _print_list(
            "Fine with made-up arguments, but nothing in the source shows what these keep:",
            [f"{row['cls']}: {', '.join(row['unsure'])}" for row in unsure],
            None,
        )
    elif unsure:
        print(
            f"\nOf the fine ones, {len(unsure)} keep something and nothing in the source shows what "
            "it is (--all lists them)"
        )
    _print_fixes(new, "new " if len(new) < len(faults) else "")
    _print_list(
        "Not confirmed, a real pool delivered these:",
        [row["cls"] for row in rows["not confirmed"]],
        None,
    )
    _print_list(
        "Fails with made-up arguments passed by keyword; no such call was found (warning):",
        [row["cls"] for row in result["classes"] if row.get("by_keyword")],
        None if show_all else 10,
    )
    inside = Counter(row.get("module") for row in result["classes"])
    _print_list(
        "Only the main thread can import these (warning). A pool unpickles in another thread, so it breaks "
        "or hangs unless the parent has imported them before:",
        [
            f"{module} ({_count(inside[module], 'class', 'es')}): {why}"
            for module, why in sorted(result.get("main_thread_only", {}).items())
        ],
        None if show_all else 10,
    )
    if result.get("threads_cut_at"):
        print(
            f"\nNot every module was tried outside the main thread, first {result['threads_cut_at']}"
        )
    _print_list(
        "Not checked:",
        [f"{row['cls']}: {row['error']}" for row in rows["not checked"]],
        None if show_all else 10,
    )
    _print_list("Not imported:", failed, None if show_all else 5)
    behind = Counter(row["behind"] for row in result["classes"] if row.get("behind"))
    _print_list(
        "Checked although the package around them did not import:",
        [f"{_count(n, 'class', 'es')} of {module}" for module, n in sorted(behind.items())],
        None if show_all else 5,
    )
    _print_missing(result)
    _print_list(
        "Left out:",
        [f"{module}: {why}" for module, why in result["left_out"].items()],
        None if show_all else 3,
    )
    return new


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="pickleproof", description=__doc__)
    parser.add_argument("package", help="import name, for example groq or google.api_core")
    parser.add_argument("--baseline", metavar="FILE", help="known failures; only new ones count")
    parser.add_argument("--write-baseline", metavar="FILE", help="save today's failures and exit 0")
    parser.add_argument("--json", metavar="FILE", help="write everything found to FILE")
    parser.add_argument(
        "--timeout",
        type=float,
        default=240,
        help="seconds for the import and the checks, and at most as many again for the imports "
        "outside the main thread (default 240)",
    )
    parser.add_argument(
        "--no-proof", action="store_true", help="do not raise the exceptions in a real pool"
    )
    parser.add_argument(
        "--mp-pool", action="store_true", help="try multiprocessing.Pool as well (12 s each)"
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exit with 2 if a module could not be imported or a class not be checked",
    )
    parser.add_argument("--all", action="store_true", help="do not shorten long lists")
    options = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    if options.baseline and not Path(options.baseline).is_file():
        parser.error(f"no baseline at {options.baseline}; --write-baseline makes one")
    try:
        known = read_baseline(options.baseline) if options.baseline else set()
    except (OSError, ValueError) as err:
        parser.error(f"cannot read {options.baseline}: {err}")
    result = _run.audit(options.package, options.timeout)
    if not options.no_proof:
        faults = [r for r in result["classes"] if r["outcome"] in FAULTS and r["key"] not in known]
        chosen = _representatives(faults)
        classes = [r for r in result["classes"] if r.get("module") and not r.get("behind")]
        modules = sorted({row["module"] for row in classes})
        stop = threading.Event()
        with ThreadPoolExecutor(1) as beside:
            # An import that needs far longer than the whole check did hangs.
            silence = min(60, max(15, 2 * result["seconds"]))
            threads = beside.submit(_run.only_in_main, modules, options.timeout, silence, stop)
            try:
                proofs = _run.prove(chosen, mp_pool=options.mp_pool)
                result["main_thread_only"], result["threads_cut_at"] = threads.result()
            finally:
                stop.set()  # after Ctrl-C nobody waits for it
        for row in chosen:
            row.update(proofs.get(row["cls"], {"proof": "not proven: out of time"}))
            if row["proof"] == "arrives":
                row["outcome"] = "not confirmed"
    if options.json:
        Path(options.json).write_text(json.dumps(result, indent=1), encoding="utf-8")
    new = report(result, known, options.all)
    incomplete = result["error"] or result["import_cut_at"]
    if options.strict and result["failed_imports"]:
        incomplete = "not every module was imported"
    unchecked = [
        f"{r['cls']} not checked" for r in result["classes"] if r["outcome"] == "not checked"
    ]
    if options.write_baseline and incomplete:
        print("The baseline was not written because the check is incomplete.")
        return 2
    if options.write_baseline:
        keys = {r["key"] for r in result["classes"] if r["outcome"] in FAULTS}
        keys.update(unchecked if options.strict else ())
        write_baseline(options.write_baseline, keys)
        print(f"\nSaved {_count(len(keys), 'known failure')} to {options.write_baseline}")
        return 0
    if new:
        return 1
    if options.strict and set(unchecked) - known:
        print(
            f"With --strict, {_count(len(set(unchecked) - known), 'class', 'es')} not checked is a failure."
        )
        return 2
    return 2 if incomplete else 0
