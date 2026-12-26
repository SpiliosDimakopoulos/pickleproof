"""Checks the exceptions that a test suite catches with `pytest.raises` or `assertRaises`.

From Python 3.12 also those that a file of the tests catches in another way, such as `except`.

Off by default. `--pickleproof=report`, or `pickleproof = report` in the ini file, lists the findings
after the run; with `fail` an exception of the project that breaks a pool, cannot be sent or
arrives as another class also fails it.
"""

from __future__ import annotations

import contextlib
import importlib.metadata
import io
import logging
import os
import re
import sys
import unittest.case
import weakref
from collections import Counter
from functools import partial

import pytest

from ._check import CHANGED, CRASH, OK, REPLACED, UNSENDABLE, check, class_name
from ._light import light
from .cli import read_baseline, write_baseline

_PER_CLASS = 20  # instances to check, as they may hold different data
# Messages written by Python itself, which contain names but no values.
_PYTHON_SAYS = re.compile(
    r"[\w.<>]+\(\) (missing \d+ required [\w -]+: [\w', ]+|takes [\w ]+ but \d+ [\w ]+"
    r"|got an unexpected keyword argument '\w+')"
    r"|cannot pickle '[\w.]+' object"
)
_ZERO = (
    "It sees exceptions of the project and its dependencies that tests catch with pytest.raises or"
    " assertRaises" + (", or in a file of the tests." if hasattr(sys, "monitoring") else ".")
)
# Taken now: this code also runs while a test has patched them.
_normpath, _StringIO = os.path.normpath, io.StringIO
_loggers = logging.root.manager
_WINDOWS = os.name == "nt"
_MOCK = re.compile(r"unittest\.mock\.|'(NonCallable)?(Magic|Async)?Mock' object|test\S*<locals>")
_TEST_FILE = re.compile(
    r"(^|[\\/])(tests?|testing)[\\/]|(^|[\\/])(test_[^\\/]*|[^\\/]*_test|conftest)\.py$"
)


def pytest_addoption(parser):
    help_text = "check that caught exceptions survive a process pool: off (default), report or fail"
    parser.getgroup("pickleproof").addoption(
        "--pickleproof", choices=("report", "fail", "off"), default=None, help=help_text
    )
    parser.getgroup("pickleproof").addoption(
        "--pickleproof-write-baseline",
        metavar="FILE",
        default=None,
        help="save today's findings as known",
    )
    parser.addini("pickleproof", help_text, default="off")
    parser.addini(
        "pickleproof_baseline", "file with known findings, relative to the root folder", default=""
    )


def pytest_configure(config):
    mode = config.getoption("--pickleproof") or config.getini("pickleproof")
    if mode not in ("report", "fail", "off"):
        raise pytest.UsageError(f"pickleproof must be report, fail or off, not {mode!r}")
    if mode == "off" and config.getoption("--pickleproof-write-baseline"):
        mode = "report"
    if mode != "off":
        config.pluginmanager.register(Watcher(config, mode), "pickleproof-watcher")


class Watcher:
    def __init__(self, config, mode: str):
        self.config, self.mode = config, mode
        # pytest before 6.1 has no rootpath
        given = str(getattr(config, "rootpath", None) or config.rootdir)
        self.root = os.path.realpath(given)
        self.cwd = os.getcwd()
        # pytest's root can be the folder of the tests, with the project above it
        project = _project_folder(os.path.abspath(given), self.cwd)
        self.home = os.path.realpath(project)
        self.roots = tuple(_slashes(path).rstrip("/") + "/" for path in (project, self.home))
        self.names = _own_names(project) | _own_names(self.root)
        self.seen = Counter()
        self.caught: list = []  # by the running test
        self.last: list = []  # weak references to the latest of them
        self.files: dict = {}  # file name -> whether it belongs to the tests
        self.found: dict = {}  # on the controller: key -> finding
        self.checked: set = set()
        self.failed: dict = {}  # class -> name of an error in the check itself
        self.elsewhere: dict = {}  # class -> (its file, which may be behind a link, and whose it is)
        self.undo: list = []
        self._patch()

    def _patch(self):
        wrapped = set()
        for module, names in (
            ("_pytest.raises", ("RaisesExc", "RaisesGroup")),
            ("_pytest.python_api", ("RaisesContext",)),
        ):
            for name in names:
                cls = getattr(sys.modules.get(module), name, None)
                if cls is not None and cls not in wrapped and "__exit__" in vars(cls):
                    wrapped.add(cls)
                    self._wrap_exit(cls)
        self._wrap_exit(unittest.case._AssertRaisesContext)
        if "_pytest.raises" not in sys.modules:
            self._wrap_old_raises()
        self._watch_handlers()

    def _watch_handlers(self):
        """See what the tests and their helpers catch without `pytest.raises`. Needs Python 3.12."""
        monitoring = getattr(sys, "monitoring", None)
        for tool in (3, 4) if monitoring else ():  # the numbers without a fixed use
            try:
                monitoring.use_tool_id(tool, "pickleproof")
            except ValueError:
                continue
            event = monitoring.events.EXCEPTION_HANDLED
            monitoring.register_callback(tool, event, self._handled)
            monitoring.set_events(tool, event)
            self.undo += [
                partial(monitoring.free_tool_id, tool),
                partial(monitoring.register_callback, tool, event, None),
                partial(monitoring.set_events, tool, 0),
            ]
            return

    def _handled(self, code, offset, exc):
        # An error that leaves this function is handled at the same place in the test, which calls
        # this function again, without end. One that a signal raises, such as KeyboardInterrupt or
        # the end of a time limit, is no Exception and comes back only once.
        try:
            name = code.co_filename
            ours = self.files.get(name)
            if ours is None:
                ours = self.files[name] = self._of_the_tests(name)
            if ours:
                self.note(exc)
        except Exception:
            pass

    def _of_the_tests(self, path: str) -> bool:
        if path.startswith("<"):
            return False
        inside = self._inside(path)
        _, installed, after = (inside or _slashes(path)).rpartition("site-packages/")
        if installed:
            return self._named(after.replace("/", ".")) and bool(_TEST_FILE.search(after))
        return bool(inside and _TEST_FILE.search(inside))

    def _named(self, dotted: str) -> bool:
        """Whether a dotted name belongs to a package that the project installs."""
        parts = dotted.split(".")
        return any(".".join(parts[: n + 1]) in self.names for n in range(len(parts)))

    def _inside(self, path: str) -> str | None:
        """The path from the project's folder on, or None if it is elsewhere.

        Decided by the text alone: a test may have replaced the functions that ask the disk, and
        an answer that it prepared for the project must not go to us.
        """
        path = _slashes(path)
        if not (path.startswith("/") or path[1:3] == ":/"):
            path = _slashes(self.cwd + "/" + path)
        for root in self.roots:
            if path.startswith(root) or (_WINDOWS and path.lower().startswith(root.lower())):
                return path[len(root) :]
        return None

    def _wrap_exit(self, cls):
        original = cls.__exit__

        def __exit__(context, exc_type, exc, tb):
            __tracebackhide__ = True
            caught = original(context, exc_type, exc, tb)
            if caught and exc is not None:
                self.note(exc)
            return caught

        cls.__exit__ = __exit__
        self.undo.append(lambda: setattr(cls, "__exit__", original))

    def _wrap_old_raises(self):
        """Before pytest 8.4 `raises(Error, func)` did not go through the context manager."""
        original = pytest.raises

        def raises(expected_exception, *args, **kwargs):
            __tracebackhide__ = True
            info = original(expected_exception, *args, **kwargs)
            if args:
                self.note(info.value)
            return info

        pytest.raises = raises
        self.undo.append(lambda: setattr(pytest, "raises", original))

    def pytest_unconfigure(self):
        while self.undo:
            self.undo.pop()()

    def note(self, exc: BaseException) -> None:
        """Keep an exception for later: a check in the middle of the test could change its result.

        So could keeping it, as its traceback holds the objects of the test. So a copy without the
        traceback is kept. The ones that are never checked are not kept. An error in here must not
        reach the test.
        """
        with contextlib.suppress(Exception):
            self._note(exc)

    def _note(self, exc: BaseException) -> None:
        if _not_ours(type(exc)):
            return
        for ref, index in self.last:
            if ref() is exc:  # seen on its way through another handler
                if index < len(self.caught):
                    self.caught[index] = _to_keep(exc)
                return
        name = class_name(type(exc))
        if self.seen[name] < _PER_CLASS:
            self.seen[name] += 1
            try:
                self.last = [*self.last[-4:], (weakref.ref(exc), len(self.caught))]
            except TypeError:  # its class has slots only
                pass
            self.caught.append(_to_keep(exc))

    def _finding(self, exc: BaseException):
        path = getattr(sys.modules.get(type(exc).__module__), "__file__", None) or ""
        owner = None if _not_ours(type(exc)) else self._owner(class_name(type(exc)), path)
        if owner is None:
            return None
        with _modules_as_they_were(type(exc).__module__):
            result = check(exc)
            if result.outcome == UNSENDABLE and (
                _MOCK.search(result.error) or _reloaded(type(exc))
            ):
                return None  # a mock or a reload of the test, not the exception itself
        return {
            "cls": result.cls,
            "owner": owner,
            "file": path,
            "outcome": result.outcome,
            "key": result.key,
            "error_type": result.error_type,
            "changes": [str(c) for c in result.changes],
            "error": _safe_text(result),
        }

    def _owner(self, name: str, path: str):
        """Return "project", "dependency", or None for classes defined in tests."""
        inside = self._inside(path) if path else None
        outside = inside is None or "site-packages" in inside
        if not outside and _TEST_FILE.search(inside):
            return None
        _, installed, after = _slashes(path).rpartition("site-packages/")
        if installed and self._named(after.replace("/", ".")) and _TEST_FILE.search(after):
            return None
        return "project" if self._named(name) or not outside else "dependency"

    def _of_another(self, path: str) -> bool:
        """Whether a file outside the project is installed or lies in the folder of another project."""
        if "site-packages" in path or "dist-packages" in path:
            return True
        folder = os.path.dirname(path)
        while not self.home.startswith(
            os.path.join(folder, "")
        ):  # what holds this project too says nothing
            if _is_project(folder):
                return True
            folder, below = os.path.dirname(folder), folder
            if folder == below:
                break
        return False

    def _follow_links(self):
        """Look again at whose the classes are, now that no test has patched `os`.

        Of a file only its folder is followed: some build tools link every file of a project.
        """
        for name, (path, before) in self.elsewhere.items():
            try:
                given = os.path.join(self.cwd, path)
                folder, file = os.path.split(given)
                behind = os.path.join(os.path.realpath(folder), file)
                owner = self._owner(name, behind)
                if owner == "dependency":
                    real = os.path.realpath(given)
                    owner = self._owner(name, real)
                    # Known by its name, or by a worker in another folder, or its own source
                    # that is kept in another folder.
                    if (before, owner) == ("project", "dependency") and (
                        self._inside(given) is None
                        or not (self._of_another(behind) or self._of_another(real))
                    ):
                        owner = "project"
            except (OSError, ValueError):
                continue
            if owner is None:
                self.checked.discard(name)
            for key in [k for k, f in self.found.items() if f["cls"] == name]:
                if owner is None:
                    del self.found[key]
                else:
                    self.found[key]["owner"] = owner

    # Findings go out on the test report, which xdist passes on to the controller.

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self):
        outcome = yield
        caught, self.caught, self.last = self.caught, [], []
        if not caught:
            return
        findings = []
        with _quiet():
            for exc in caught:
                try:
                    findings.append(self._finding(exc))
                except KeyboardInterrupt:
                    raise
                except BaseException as err:  # `pytest.fail` too: must not affect the test
                    findings.append({"cls": class_name(type(exc)), "failed": type(err).__name__})
        if any(findings):
            outcome.get_result().pickleproof = [f for f in findings if f]

    def pytest_runtest_logreport(self, report):
        for finding in getattr(report, "pickleproof", ()):
            if "failed" in finding:
                self.failed.setdefault(finding["cls"], finding["failed"])
                continue
            self.checked.add(finding["cls"])
            if finding["file"]:
                self.elsewhere[finding["cls"]] = finding["file"], finding["owner"]
            if finding["outcome"] != OK:
                self.found.setdefault(finding["key"], {**finding, "test": report.nodeid})

    def _faults(self):
        path = self.config.getini("pickleproof_baseline")
        path = os.path.join(self.root, path) if path else ""
        known = read_baseline(path) if os.path.isfile(path) else set()
        return [
            f
            for f in self.found.values()
            if f["outcome"] != CHANGED and f["owner"] == "project" and f["key"] not in known
        ]

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session):
        if hasattr(self.config, "workerinput"):
            return
        self._follow_links()
        target = self.config.getoption("--pickleproof-write-baseline")
        if target:
            # Classes that this run did not see, for example because of -k, stay in the file.
            old = read_baseline(target) if os.path.isfile(target) else ()
            unseen = {k for k in old if k.partition(" ")[0] not in self.checked}
            write_baseline(
                target,
                unseen
                | {
                    f["key"]
                    for f in self.found.values()
                    if f["outcome"] != CHANGED and f["owner"] == "project"
                },
            )
        elif self.mode == "fail" and session.exitstatus == 0 and self._faults():
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def pytest_terminal_summary(self, terminalreporter):
        faults = self._faults()
        changed = [
            f for f in self.found.values() if f["outcome"] == CHANGED and f["owner"] == "project"
        ]
        others = sorted(
            {
                f["cls"]
                for f in self.found.values()
                if f["owner"] == "dependency" and f["outcome"] == CRASH
            }
        )
        write = terminalreporter.write_line
        for name, error in sorted(self.failed.items()):
            write(f"pickleproof itself failed on {name}: {error}")
        if self.failed and not self.checked:
            return
        if not self.checked:
            write(f"pickleproof: 0 exceptions checked. {_ZERO}")
            return
        if not (faults or changed or others):
            rest = "." if self.failed else ", nothing to report."
            write(f"pickleproof: {len(self.checked)} exception classes checked{rest}")
            return
        terminalreporter.section("pickleproof")
        for finding in sorted(faults, key=lambda f: f["key"]):
            what = {
                CRASH: "breaks a process pool",
                UNSENDABLE: "cannot be sent from a worker",
                REPLACED: "arrives as another class",
            }[finding["outcome"]]
            write(f"{finding['cls']} {what}: {finding['error_type']}{finding['error']}")
            write(f"    raised in {finding['test']}")
        for finding in sorted(changed, key=lambda f: f["key"]):
            write(f"{finding['cls']} arrives changed: {', '.join(finding['changes'][:6])}")
        if others:
            write(f"Also break a pool, in dependencies: {', '.join(others)}")
        write(f"Exception classes checked: {len(self.checked)}.")
        packages = sorted({f["cls"].partition(".")[0] for f in faults})
        if packages:
            write(f"For a proof and a fix: pickleproof {packages[0]}")


def _to_keep(exc):
    copy = light(exc)
    return exc if copy is None else copy


def _not_ours(cls) -> bool:
    """Builtins and classes defined inside a function; decided by name, without touching files."""
    top = str(cls.__module__ or "").partition(".")[0]
    return (
        "<locals>" in cls.__qualname__
        or top in ("builtins", "__main__")
        or top in getattr(sys, "stdlib_module_names", ())
    )


@contextlib.contextmanager
def _modules_as_they_were(module: str):
    """If a test took this module away, the check imports it again: take that copy away too."""
    if module in sys.modules:
        yield
        return
    top, held, name = module.partition(".")[0], [], module
    while "." in name:  # a package also has its modules as attributes
        name, _, child = name.rpartition(".")
        if name in sys.modules:
            held.append((vars(sys.modules[name]), child))
    before, held = set(sys.modules), [(space, c, c in space, space.get(c)) for space, c in held]
    try:
        yield
    finally:
        if module in sys.modules:
            for name in set(sys.modules) - before:
                if name.partition(".")[0] == top:
                    del sys.modules[name]
            for space, child, there, value in held:
                if there:
                    space[child] = value
                else:
                    space.pop(child, None)


def _reloaded(cls) -> bool:
    """Whether a test loaded the module again, so that pickle finds the new copy of this class.

    Where the file itself has two classes of that name it is a fault of the project.
    """
    module = now = sys.modules.get(cls.__module__)
    for part in cls.__qualname__.split("."):
        now = getattr(now, part, None)
    if not isinstance(now, type) or now is cls or class_name(now) != class_name(cls):
        return False
    try:
        with open(module.__file__, encoding="utf-8") as file:
            found = re.findall(rf"^\s*class\s+{re.escape(cls.__name__)}\b", file.read(), re.M)
    except Exception:
        return False
    return len(found) == 1


@contextlib.contextmanager
def _quiet():
    """Unpickling runs the constructor again: do not show what it logs or prints."""
    before = _loggers.disable
    _disable(logging.CRITICAL)
    try:
        with contextlib.redirect_stdout(_StringIO()), contextlib.redirect_stderr(_StringIO()):
            yield
    finally:
        _disable(before)


def _disable(level):
    """What `logging.disable` does, which a test may have patched."""
    _loggers.disable = level
    _loggers._clear_cache()


def _safe_text(result) -> str:
    """The error message if it has no values in it; others may contain a token or a header."""
    match = result.error_type == "TypeError" and _PYTHON_SAYS.fullmatch(result.error)
    return ": " + result.error[:200] if match else ""


def _slashes(path: str) -> str:
    path = _normpath(path)
    return path.replace("\\", "/") if _WINDOWS else path


def _is_project(folder: str) -> bool:
    if os.path.isfile(os.path.join(folder, "setup.py")):
        return True
    for name, section in (
        ("pyproject.toml", r"^\[(project|tool\.poetry)\]"),
        ("setup.cfg", r"^\[metadata\]"),
    ):
        with contextlib.suppress(OSError, ValueError):
            with open(os.path.join(folder, name), encoding="utf-8") as file:
                if re.search(section, file.read(), re.M):
                    return True
    return False


def _project_folder(root: str, start: str) -> str:
    """The folder of the project, which is above pytest's root if that has only the tests.

    It goes up from a folder named after tests, or as far as the folder where pytest was started,
    and never out of a repository.
    """
    start = os.path.join(os.path.normcase(os.path.realpath(start)), "")
    folder, without_file = root, root
    while not _is_project(folder):
        above = os.path.dirname(folder)
        whole_disk = above == os.path.dirname(above)
        if whole_disk or os.path.exists(os.path.join(folder, ".git")):
            return without_file
        started = os.path.join(os.path.normcase(os.path.realpath(above)), "").startswith(start)
        if not (started or _named_after_tests(folder)):
            return without_file
        if folder == root and started and _named_after_tests(root):
            without_file = above  # if no folder has the file of a project
        folder = above
    return folder


def _named_after_tests(folder: str) -> bool:
    return os.path.basename(folder) in ("test", "tests", "testing")


def _own_names(root: str) -> set:
    """Import names of the project, when its tests run against an installed copy."""
    try:
        with open(os.path.join(root, "pyproject.toml"), encoding="utf-8") as file:
            match = re.search(
                r"^\[(?:project|tool\.poetry)\]\s*$.*?^name\s*=\s*[\"']([^\"']+)",
                file.read(),
                re.M | re.S,
            )
        if not match:
            return set()
        files = importlib.metadata.distribution(match[1]).files or []
        code = [f.parts for f in files if f.suffix in (".py", ".pyd", ".so") and f.parts[0] != ".."]
        packages = {parts[:-1] for parts in code if parts[-1].partition(".")[0] == "__init__"}
        names = set()
        for *folders, file in code:
            parts = (*folders, file.partition(".")[0])
            # Others may install into a folder without __init__.py too, such as google.
            top = next((n for n in range(1, len(parts)) if parts[:n] in packages), len(parts))
            if parts[0] not in ("tests", "test", "__pycache__"):
                names.add(".".join(parts[:top]))
        return names
    except Exception:
        return set()
