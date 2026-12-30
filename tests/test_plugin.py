import json
import os
import sys
import textwrap
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from pickleproof._watcher import Watcher, _own_names, _project_folder, _slashes

LIB = """
import logging

class Broken(Exception):
    def __init__(self, message, *, token):
        super().__init__(message)
        self.token = token

class Good(Exception):
    pass

def swallow():
    try: raise Good("x")
    except Good: pass

class Quoting(Exception):
    def __init__(self, token):
        super().__init__(token)
        if token != "sk-secret" or getattr(Quoting, "made", False):
            raise ValueError("bad token " + token)
        Quoting.made = True

class Noisy(Exception):
    def __init__(self, message, connection=None):
        super().__init__(message)
        self.connection = connection
        logging.getLogger("lib").error("made")
        print("made")

    def __reduce__(self):
        del self.connection
        return super().__reduce__()
"""
SUITE = """
import unittest
import pytest
from pytest import raises
import lib

def boom():
    raise lib.Broken("m", token="sk-secret")

def quoting():
    raise lib.Quoting("sk-secret")
"""
FORMS = {
    "with": """
def test_a():
    with pytest.raises(lib.Broken): boom()
""",
    "alias": """
def test_a():
    with raises(lib.Broken, match='m'): boom()
""",
    "callable": """
def test_a():
    pytest.raises(lib.Broken, boom)
""",
    "unittest": """
class T(unittest.TestCase):
    def test_a(self):
        with self.assertRaises(lib.Broken): boom()
""",
    "unittest callable": """
class T(unittest.TestCase):
    def test_a(self):
        self.assertRaises(lib.Broken, boom)
""",
    "fixture": """
@pytest.fixture
def f():
    with raises(lib.Broken): boom()

def test_a(f): pass
""",
}


@pytest.fixture
def run(pytester):
    def run(body, *args, runner="runpytest_subprocess"):
        if not any(arg.startswith("--pickleproof") for arg in args):
            args = ("--pickleproof=report", *args)
        pytester.makepyfile(lib=LIB, test_suite=SUITE + "\n" + body)
        return getattr(pytester, runner)(*args)

    return run


@pytest.mark.parametrize("form", FORMS)
def test_sees_every_way_to_catch(run, form):
    result = run(FORMS[form])
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(
        ["lib.Broken breaks a process pool: TypeError: *token*", "*raised in test_suite.py::*"]
    )
    assert result.ret == 0


def test_fail_mode_and_baseline(run, pytester):
    assert run(FORMS["with"], "--pickleproof=fail").ret == 1
    assert run(FORMS["with"], "--pickleproof-write-baseline=known.txt").ret == 0
    pytester.makeini("[pytest]\npickleproof = fail\npickleproof_baseline = known.txt")
    result = pytester.runpytest_subprocess()
    assert result.ret == 0
    result.stdout.no_fnmatch_line("*breaks a process pool*")


def test_baseline_keeps_classes_that_the_run_did_not_see(run, pytester):
    known = pytester.path / "new" / "known.txt"
    option = f"--pickleproof-write-baseline={known}"
    run(FORMS["with"], option)
    before = known.read_text()
    assert "lib.Broken crash" in before
    run(FORMS["with"], option, "-k", "nothing")
    assert known.read_text() == before


def test_a_check_does_not_change_the_test(run):
    result = run(
        "def test_a(caplog, capsys):\n"
        "    with raises(lib.Noisy) as caught: raise lib.Noisy('m', 'c')\n"
        "    assert caught.value.connection\n"
        "    assert len(caplog.records) == 1 and capsys.readouterr().out == 'made\\n'"
    )
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["lib.Noisy arrives changed: attribute connection"])


@pytest.mark.parametrize("error", ["ZeroDivisionError('x')", "lib.Broken('x', token=1)"])
def test_the_objects_of_the_test_are_not_kept(run, error):
    """The traceback of a kept exception would do that. Found with the suite of scrapy."""
    result = run(f"""
import gc, weakref

class Thing:
    pass

def fail(thing):
    raise {error}

def test_a():
    thing = Thing()
    ref = weakref.ref(thing)
    gc.disable()
    try:
        with pytest.raises(Exception):
            fail(thing)
        del thing
        assert ref() is None
    finally:
        gc.enable()
""")
    result.assert_outcomes(passed=1)


HANDLERS = {
    "except": """
def test_a():
    try: boom()
    except lib.Broken: pass
""",
    "helper": """
import contextlib

@contextlib.contextmanager
def expect(kind):
    try: yield
    except kind: pass
    else: assert False

def test_a():
    with expect(lib.Broken): boom()
""",
    "suppress": """
import contextlib

def test_a():
    with contextlib.suppress(lib.Broken): boom()
""",
}


@pytest.mark.skipif(not hasattr(sys, "monitoring"), reason="needs Python 3.12")
@pytest.mark.parametrize("form", HANDLERS)
def test_sees_what_the_tests_catch_themselves(run, form):
    result = run(HANDLERS[form])
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["lib.Broken breaks a process pool: TypeError: *token*"])


PATCHED = """
import faulthandler, os, pickle
from unittest import mock

@pytest.fixture(autouse=True)
def limit():
    faulthandler.dump_traceback_later(20, exit=True)  # the fault ate all memory of the machine
    yield
    faulthandler.cancel_dump_traceback_later()

@pytest.fixture
def ask(monkeypatch):
    ask = mock.Mock(side_effect=["a", "b"])
    monkeypatch.setattr(os.path, "realpath", ask)
    monkeypatch.setattr(pickle, "loads", ask)
    return ask

def test_a(ask):
"""


@pytest.mark.parametrize(
    "catch",
    [
        "with raises(lib.Broken): boom()",
        pytest.param(
            "try: boom()\n        except lib.Broken: pass",
            marks=pytest.mark.skipif(not hasattr(sys, "monitoring"), reason="needs Python 3.12"),
        ),
    ],
)
def test_a_test_that_patches_os_keeps_its_answers(run, catch):
    result = run(
        f"""{PATCHED}
    with mock.patch.multiple(os, getcwd=ask, lstat=ask, stat=ask):
        {catch}
    assert [os.path.realpath('x'), os.path.realpath('y')] == ['a', 'b']
"""
    )
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["lib.Broken breaks a process pool: TypeError: *token*"])


@pytest.mark.skipif(not hasattr(sys, "monitoring"), reason="needs Python 3.12")
@pytest.mark.parametrize("error, outcome", [("StopIteration", "passed"), ("KeyboardInterrupt", "")])
def test_an_error_of_our_own_does_not_come_back_without_end(run, error, outcome):
    result = run(f"""
import faulthandler
from pickleproof import _watcher

def test_a(monkeypatch):
    faulthandler.dump_traceback_later(20, exit=True)
    calls = []
    def broken(self, exc):
        calls.append(exc)
        if len(calls) == 1:
            raise {error}
    monkeypatch.setattr(_watcher.Watcher, "note", broken)
    try: boom()
    except lib.Broken: pass
    finally:
        faulthandler.cancel_dump_traceback_later()
        monkeypatch.undo()
        assert len(calls) < 4
""")
    if outcome:
        result.assert_outcomes(passed=1)
    else:
        assert result.ret == pytest.ExitCode.INTERRUPTED


def _link(link, real):
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(real), str(link))  # a link would need a right
    else:
        link.symlink_to(real, target_is_directory=True)
    return link


def test_a_root_behind_a_link(pytester, monkeypatch):
    real = pytester.mkdir("real")
    (real / "lib.py").write_text(LIB)
    (real / "test_suite.py").write_text(SUITE + FORMS["with"])
    link = _link(pytester.path / "link", real)
    for folder in (link, real):
        monkeypatch.chdir(folder)
        for where in (link, real):
            result = pytester.runpytest_subprocess("--pickleproof=fail", str(where))
            result.stdout.fnmatch_lines(["lib.Broken breaks a process pool: TypeError: *token*"])
            assert result.ret == 1


PROJECT = '[project]\nname = "app"\nversion = "1"\n'


@pytest.mark.parametrize(
    "ini, project, start",
    [
        ("tests/pytest.ini", {"pyproject.toml": PROJECT}, "."),
        ("tests/pytest.ini", {"pyproject.toml": PROJECT}, "tests"),
        ("tests/pytest.ini", {"setup.cfg": "[metadata]\nname = app\n"}, "tests"),
        ("tests/pytest.ini", {}, "."),
        ("tests/unit/pytest.ini", {"setup.py": ""}, "."),
        ("checks/pytest.ini", {"setup.py": ""}, "."),
        ("tests/pyproject.toml", {"pyproject.toml": PROJECT}, "."),
        ("pytest.ini", {}, "."),
    ],
)
def test_the_project_is_above_a_root_of_tests(pytester, monkeypatch, ini, project, start):
    home = pytester.mkdir("home")
    tests = (home / ini).parent if "/" in ini else home / "tests"
    (home / "src").mkdir()
    tests.mkdir(parents=True)
    (home / ini).write_text("[tool.other]\n" if ini.endswith("toml") else "[pytest]\n")
    for name, text in project.items():
        (home / name).write_text(text)
    (home / "src" / "lib.py").write_text(LIB)
    (tests / "test_help.py").write_text(LIB)
    (tests / "test_suite.py").write_text(
        SUITE
        + FORMS["with"]
        + "\ndef test_b():\n    import test_help\n"
        + "    with raises(test_help.Broken): raise test_help.Broken('', token=1)\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(home / "src"), prepend=os.pathsep)
    monkeypatch.chdir(home / start)
    suite = os.path.relpath(tests / "test_suite.py")
    result = pytester.runpytest_subprocess("--pickleproof=fail", suite)
    result.stdout.fnmatch_lines([f"rootdir: *{os.path.normpath(ini).rpartition(os.sep)[0]}*"])
    result.stdout.fnmatch_lines(
        ["lib.Broken breaks a process pool: TypeError: *token*", "Exception classes checked: 1."]
    )
    assert result.ret == 1


def test_which_folder_is_the_project(tmp_path):
    def folder(root, start):
        return os.path.relpath(
            _project_folder(str(tmp_path / root), str(tmp_path / start)), tmp_path
        )

    one, two = tmp_path / "one", tmp_path / "two"
    for path in (one / "tests", two / "tests" / "unit"):
        path.mkdir(parents=True)
    (one / "setup.py").write_text("")
    # Of several projects in one repository only that of the tests.
    assert folder("one/tests", ".") == folder("one/tests", "one/tests") == "one"
    assert folder("one", ".") == "one"
    # Not above the start, unless the folder is named after tests.
    (tmp_path / "setup.py").write_text("")
    assert folder("two", "two") == "two"
    assert folder("two/tests/unit", "two/tests/unit") == os.path.join("two", "tests", "unit")
    assert folder("two", ".") == "."
    # A repository can be named after tests itself.
    alone = tmp_path / "three" / "test"
    (alone / "tests").mkdir(parents=True)
    assert folder("three/test", "three/test") == os.path.join("three", "test")
    (tmp_path / "three" / "setup.py").write_text("")
    assert folder("three/test", "three/test") == "three"
    (alone / ".git").mkdir()
    assert folder("three/test", "three/test") == os.path.join("three", "test")
    assert folder("three/test/tests", "three/test") == os.path.join("three", "test")
    # Tests with a project file of their own are a project.
    (two / "tests" / "pyproject.toml").write_text(PROJECT)
    assert folder("two/tests", "two") == os.path.join("two", "tests")


@pytest.mark.parametrize("args", [(), ("-n1",)])
def test_a_module_behind_a_link(pytester, monkeypatch, args):
    """Its path does not start with the root folder, and it is of the project all the same."""
    if args:
        pytest.importorskip("xdist")
    real = pytester.mkdir("real")
    (real / "src").mkdir()
    (real / "src" / "lib.py").write_text(LIB)
    (real / "src" / "test_help.py").write_text("class Mine(Exception):\n    pass\n")
    (real / "test_suite.py").write_text(
        SUITE
        + FORMS["with"]
        + "\ndef test_b():\n    import test_help\n"
        + "    with raises(test_help.Mine): raise test_help.Mine()\n"
    )
    link = _link(pytester.path / "link", real / "src")
    monkeypatch.setenv("PYTHONPATH", str(link), prepend=os.pathsep)
    monkeypatch.chdir(real)
    result = pytester.runpytest_subprocess(
        "--pickleproof=fail", f"--rootdir={real}", "test_suite.py", *args
    )
    result.assert_outcomes(passed=2)
    result.stdout.fnmatch_lines(
        ["lib.Broken breaks a process pool: TypeError: *token*", "Exception classes checked: 1."]
    )
    assert result.ret == 1


@pytest.mark.parametrize("args", [(), ("-n1",)])
@pytest.mark.parametrize("another", [True, False])
def test_a_folder_linked_into_the_project(pytester, monkeypatch, args, another):
    """`fail` lets it pass if it belongs to another project, and not if the project keeps it there."""
    if args:
        pytest.importorskip("xdist")
    elsewhere = pytester.mkdir("elsewhere")
    # The file above both projects says nothing.
    owner = elsewhere if another else pytester.path
    (owner / "pyproject.toml").write_text("[project]\nname = 'other'\n")
    (elsewhere / "lib").mkdir()
    (elsewhere / "lib" / "__init__.py").write_text(LIB)
    real = pytester.mkdir("real")
    (real / "pyproject.toml").write_text("[project]\nname = 'mine'\n")
    (real / "test_suite.py").write_text(SUITE + FORMS["with"])
    _link(real / "lib", elsewhere / "lib")
    monkeypatch.setenv("PYTHONPATH", str(real), prepend=os.pathsep)
    monkeypatch.chdir(real)
    result = pytester.runpytest_subprocess(
        "--pickleproof=fail", f"--rootdir={real}", "test_suite.py", *args
    )
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["Exception classes checked: 1."])
    assert result.ret == (0 if another else 1)


def _judged_at_the_end(home, name, path, names=()):
    """Whose a class is for the controller, after a worker has said that it is the project's."""
    watcher = object.__new__(Watcher)
    watcher.home = watcher.cwd = os.path.realpath(home)
    watcher.roots, watcher.names = (_slashes(watcher.home) + "/",), set(names)
    watcher.failed, watcher.checked, watcher.found, watcher.elsewhere = {}, set(), {}, {}
    finding = {"cls": name, "owner": "project", "outcome": "breaks", "key": name, "file": str(path)}
    watcher.pytest_runtest_logreport(SimpleNamespace(pickleproof=[finding], nodeid="t"))
    watcher._follow_links()
    return watcher.found[name]["owner"] if watcher.found else None


def test_classes_of_a_worker_in_another_folder(tmp_path):
    """The controller cannot judge the paths of a worker that has its own copy of the project."""
    for folder in ("here", "there"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "pyproject.toml").write_text("[project]\nname = 'mine'\n")
    file = tmp_path / "there" / "lib.py"
    assert _judged_at_the_end(tmp_path / "here", "lib.Broken", file) == "project"


def test_a_class_of_the_tests_behind_a_link_from_outside(tmp_path):
    home = tmp_path / "home"
    (home / "mine" / "tests").mkdir(parents=True)
    file = _link(tmp_path / "alias", home) / "mine" / "tests" / "errors.py"
    assert _judged_at_the_end(home, "mine.tests.errors.E", file, ["mine"]) is None
    file = tmp_path / "alias" / "mine" / "errors.py"
    assert _judged_at_the_end(home, "mine.errors.E", file, ["mine"]) == "project"


@pytest.mark.skipif(sys.platform == "win32", reason="a link to a file needs a right")
def test_a_linked_dependency_whose_files_are_links(tmp_path):
    """Some installers link every file to a store, which belongs to nobody."""
    for folder in ("home", "store", "env/site-packages/lib"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "store" / "errors.py").write_text("")
    file = tmp_path / "env" / "site-packages" / "lib" / "errors.py"
    file.symlink_to(tmp_path / "store" / "errors.py")
    link = _link(tmp_path / "home" / "lib", file.parent)
    assert _judged_at_the_end(tmp_path / "home", "lib.E", link / "errors.py") == "dependency"


@pytest.mark.parametrize(
    "where, file, owner",
    [
        ("other", "setup.cfg", "dependency"),
        ("other", "setup.py", "dependency"),
        ("lib/python3/dist-packages", "", "dependency"),
        ("other", "", "project"),
    ],
)
def test_what_a_linked_folder_belongs_to(tmp_path, where, file, owner):
    (tmp_path / "home").mkdir()
    (tmp_path / where / "lib").mkdir(parents=True)
    if file:
        (tmp_path / where / file).write_text("[metadata]\nname = other\n")
    link = _link(tmp_path / "home" / "lib", tmp_path / where / "lib")
    assert _judged_at_the_end(tmp_path / "home", "lib.E", link / "errors.py") == owner


@pytest.mark.parametrize("body", ["pass", "\n    with raises(lib.Broken): boom()"])
def test_a_test_that_patches_logging(run, body):
    result = run(f"""
import logging
from unittest import mock

def test_a(monkeypatch):
    monkeypatch.setattr(logging, "disable", mock.Mock(side_effect=OSError))
    {body}
""")
    result.assert_outcomes(passed=1)
    result.stdout.no_fnmatch_line("*INTERNALERROR*")
    if body != "pass":
        result.stdout.fnmatch_lines(["lib.Broken breaks a process pool: TypeError: *token*"])


def test_says_when_nothing_was_seen(run):
    result = run("def test_a():\n    lib.swallow()\n    pytest.raises(ValueError, int, 'x')")
    result.stdout.fnmatch_lines(["pickleproof: 0 exceptions checked. It sees*"])
    assert result.ret == 0


def test_an_exception_counts_once_and_as_it_was_last_seen(run):
    result = run("""
def outer():
    try: raise lib.Good("x")
    except lib.Good as error:
        error.lock = __import__("threading").Lock()
        raise

def test_a():
    with raises(lib.Good): outer()
""")
    result.stdout.fnmatch_lines(["lib.Good cannot be sent from a worker: TypeError*lock*"])


def test_xdist(run):
    pytest.importorskip("xdist")
    result = run(
        FORMS["with"]
        + "\n\ndef test_b():\n    raises(lib.Good, lambda: (_ for _ in ()).throw(lib.Good()))",
        "-n2",
        "--pickleproof=fail",
    )
    result.assert_outcomes(passed=2)
    result.stdout.fnmatch_lines(["lib.Broken breaks*", "Exception classes checked: 2."])
    assert result.ret == 1


def test_values_are_never_printed(run):
    result = run("def test_a():\n    raises(lib.Quoting, quoting)")
    result.stdout.fnmatch_lines(["lib.Quoting breaks a process pool: ValueError"])
    assert "sk-secret" not in result.stdout.str()


def test_type_errors_are_quoted_only_when_python_wrote_them():
    from pickleproof._check import Result
    from pickleproof._watcher import _safe_text

    shown = "A.__init__() missing 2 required keyword-only arguments: 'response' and 'body'"
    assert shown in _safe_text(Result("a", "crash", "TypeError", shown))
    for error in ("cannot pickle Authorization argument sk-secret", "bad argument sk-secret"):
        assert _safe_text(Result("a", "crash", "TypeError", error)) == ""


def test_an_exception_that_exits_does_not_stop_the_run(run):
    result = run(
        "class Exits(lib.Good):\n    def __str__(self): raise SystemExit(3)\n"
        "Exits.__module__ = 'lib'\n\n"
        "def test_a():\n    with raises(lib.Good): raise Exits()\n\ndef test_b(): pass"
    )
    result.assert_outcomes(passed=2)
    assert result.ret == 0


def test_only_real_mocks_are_ignored():
    from pickleproof._watcher import _MOCK

    assert _MOCK.search("Can't pickle <class 'unittest.mock.MagicMock'>: it's not the same object")
    assert not _MOCK.search("cannot pickle 'MockTransport' object")


def test_one_line_when_clean_and_silent_when_off(run, pytester):
    clean = run(
        "def test_a():\n    with raises(lib.Good): raise lib.Good('x')\n\ndef test_b():\n    with raises(ValueError): int('x')"
    )
    said = [line for line in clean.outlines if "pickleproof" in line and "plugins:" not in line]
    assert said == ["pickleproof: 1 exception classes checked, nothing to report."]
    assert "lib.Broken" not in run(FORMS["with"], "--pickleproof=off").stdout.str()
    assert "lib.Broken" not in pytester.runpytest_subprocess().stdout.str()


@pytest.mark.parametrize("args", [(), ("-n1", "-p", "xdist")], ids=["alone", "xdist"])
def test_says_when_the_check_itself_fails(run, pytester, args):
    """An error of the plugin does not reach the test, but nobody may take it for "nothing found"."""
    if args:
        pytest.importorskip("xdist")
    pytester.makeconftest(
        """
        import pickleproof._watcher as plugin
        def check(exc): raise RuntimeError("secret")
        plugin.check = check
        """
    )
    result = run(FORMS["with"], "--pickleproof=fail", *args)
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*pickleproof itself failed on lib.Broken: RuntimeError"])
    assert result.ret == 0
    assert "secret" not in result.stdout.str()
    assert "nothing to report" not in result.stdout.str()
    assert "0 exceptions checked" not in result.stdout.str()


def test_patches_are_undone(run):
    before = pytest.raises
    exits = [vars(c).get("__exit__") for c in _contexts()]
    run(FORMS["with"], runner="runpytest_inprocess")
    assert pytest.raises is before and [vars(c).get("__exit__") for c in _contexts()] == exits


def _contexts():
    import unittest.case

    return [type(pytest.raises(ValueError)), unittest.case._AssertRaisesContext]


def test_failing_raises_still_fails(run):
    result = run(
        "def test_a():\n    with raises(KeyError): boom()\n\ndef test_b():\n    with raises(KeyError): pass"
    )
    result.assert_outcomes(failed=2)
    result.stdout.fnmatch_lines(["test_suite.py:*: Failed"])
    assert "_watcher.py" not in result.stdout.str()


def test_an_exception_that_arrives_as_its_parent_fails_the_run(pytester):
    pytester.makepyfile(
        lib="""
        class Base(Exception): pass
        class Child(Base):
            def __reduce__(self): return Base, self.args
        """,
        test_it="""
        import pytest, lib
        def test_a():
            with pytest.raises(lib.Child): raise lib.Child("x")
        """,
    )
    result = pytester.runpytest_subprocess("--pickleproof=fail")
    assert result.ret == 1
    result.stdout.fnmatch_lines(["lib.Child arrives as another class: Base*"])


def test_a_guard_in_the_exception_does_not_end_the_run(run):
    """`pytest.fail` in its text is no Exception. It came after the test, so the test has passed."""
    body = """
        def test_a():
            with raises(lib.Broken): raise lib.Broken('x', token=1)

        def guard(self): pytest.fail("no text here")

        @pytest.fixture(scope="module", autouse=True)
        def armed():
            old = lib.Broken.__str__
            lib.Broken.__str__ = guard
            yield
            lib.Broken.__str__ = old
    """
    result = run(textwrap.dedent(body), "--pickleproof=fail")
    result.assert_outcomes(passed=1)
    result.stdout.no_fnmatch_line("*INTERNALERROR*")
    result.stdout.fnmatch_lines(["*pickleproof itself failed on lib.Broken: Failed"])


RELOADS = """
import importlib, sys

def test_a():
    old = lib.Good
    AGAIN
    with raises(old): raise old("x")

def test_b():
    assert STATE
"""


@pytest.mark.parametrize(
    "again, state",
    [
        ("importlib.reload(lib)", "'lib' in sys.modules"),
        ("del sys.modules['lib']", "'lib' not in sys.modules"),
        ("del sys.modules['lib']; importlib.import_module('lib')", "'lib' in sys.modules"),
    ],
)
def test_a_module_that_a_test_loads_again(run, again, state):
    body = RELOADS.replace("AGAIN", again).replace("STATE", state)
    result = run(body, "--pickleproof=fail", "-p", "no:randomly")
    result.assert_outcomes(passed=2)
    assert result.ret == 0


def test_two_classes_of_one_name_in_a_file_are_a_fault(pytester):
    pytester.makepyfile(
        twice="class E(Exception): pass\nfirst = E\nclass E(Exception): pass\n",
        test_suite="import pytest, twice\ndef test_a():\n"
        "    with pytest.raises(twice.first): raise twice.first()\n",
    )
    result = pytester.runpytest_subprocess("--pickleproof=fail")
    result.stdout.fnmatch_lines(["twice.E cannot be sent from a worker: PicklingError*"])
    assert result.ret == 1


def test_what_an_installed_project_owns(tmp_path, monkeypatch):
    files = [
        "google/cloud/app/__init__.py",
        "google/cloud/app/a/b.py",
        "google/one.py",
        "mine/__init__.py",
    ]
    files += [
        "mine/c.so",
        "flat.cpython-312-x86_64-linux-gnu.so",
        "tests/test_a.py",
        "../../bin/x.py",
    ]
    found = SimpleNamespace(files=[PurePosixPath(f) for f in files])
    monkeypatch.setattr("importlib.metadata.distribution", lambda name: found)
    (tmp_path / "pyproject.toml").write_text(PROJECT)
    watcher = object.__new__(Watcher)
    watcher.names, watcher.roots, watcher.cwd = (
        _own_names(str(tmp_path)),
        ("/home/app/",),
        "/home/app",
    )
    assert watcher.names == {"google.cloud.app", "google.one", "mine", "flat"}
    lib = "/env/lib/site-packages/"
    assert watcher._owner("google.cloud.app.a.b.E", lib + "google/cloud/app/a/b.py") == "project"
    assert watcher._owner("google.one.E", lib + "google/one.py") == "project"
    assert watcher._owner("google.api_core.E", lib + "google/api_core/x.py") == "dependency"
    assert watcher._owner("google.cloud.apple.E", lib + "google/cloud/apple.py") == "dependency"
    assert watcher._owner("mine.tests.help.E", lib + "mine/tests/help.py") is None
    assert watcher._owner("other.tests.help.E", lib + "other/tests/help.py") == "dependency"
    assert watcher._of_the_tests(lib + "mine/tests/help.py")
    assert not watcher._of_the_tests(lib + "other/tests/help.py")


@pytest.mark.parametrize("gone", [["pack.errors"], ["pack.errors", "pack"]])
def test_a_module_taken_away_comes_back_as_the_same(pytester, gone):
    pack = pytester.mkpydir("pack")
    (pack / "errors.py").write_text("class Fine(Exception): pass\n")
    pytester.makepyfile(
        "import sys, pytest, pack, pack.errors\n"
        "old, Fine = pack.errors, pack.errors.Fine\n"
        "def test_a(monkeypatch):\n"
        f"    for name in {gone}: monkeypatch.delitem(sys.modules, name)\n"
        "    with pytest.raises(Fine): raise Fine()\n"
        "def test_b():\n"
        "    from pack import errors\n"
        "    assert errors is old is sys.modules['pack.errors'] and sys.modules['pack'] is pack\n"
    )
    result = pytester.runpytest_subprocess("--pickleproof=fail", "-p", "no:randomly")
    result.assert_outcomes(passed=2)
    assert result.ret == 0


LOADED = """
import json, sys
print("LOADED", json.dumps(sorted(sys.modules)))
def test_a(): pass
"""


@pytest.mark.parametrize("mode", ["off", "report", "fail"])
def test_loads_little_before_the_tests(pytester, monkeypatch, mode):
    """eventlet replaces parts of Python when the tests start. What was loaded before keeps the old ones.

    With multiprocessing.connection it was a pool of oslo.service that then stood still, also when off.
    """
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    pytester.makepyfile(LOADED)

    def loaded(*args):
        result = pytester.runpytest_subprocess("-s", "-p", "no:cacheprovider", *args)
        result.assert_outcomes(passed=1)
        text = next(line for line in result.outlines if "LOADED" in line)
        return set(json.loads(text.partition("LOADED ")[2]))

    ours = {"pickleproof", "pickleproof.pytest_plugin"}
    more = loaded("-p", "pickleproof.pytest_plugin", f"--pickleproof={mode}") - loaded()
    if mode == "off":
        assert more == ours
    else:
        assert ours < more
        assert not more & {
            "multiprocessing.connection",
            "multiprocessing.queues",
            "multiprocessing.synchronize",
            "multiprocessing.util",
            "concurrent.futures",
            "concurrent.futures.process",
            "concurrent.futures.thread",
            "asyncio",
            "subprocess",
            "threading",
        }
