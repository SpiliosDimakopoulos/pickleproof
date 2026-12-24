import pytest

LIB = """
import logging

class Broken(Exception):
    def __init__(self, message, *, token):
        super().__init__(message)
        self.token = token

class Good(Exception):
    pass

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


def test_a_builtin_exception_is_not_kept(run):
    """Its traceback would keep the objects of the test alive. Found with the suite of scrapy."""
    result = run("""
import gc, weakref

class Thing:
    pass

def fail(thing):
    1 / 0

def test_a():
    thing = Thing()
    ref = weakref.ref(thing)
    gc.disable()
    try:
        with pytest.raises(ZeroDivisionError):
            fail(thing)
        del thing
        assert ref() is None
    finally:
        gc.enable()
""")
    result.assert_outcomes(passed=1)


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
    from pickleproof.pytest_plugin import _safe_text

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
    from pickleproof.pytest_plugin import _MOCK

    assert _MOCK.search("Can't pickle <class 'unittest.mock.MagicMock'>: it's not the same object")
    assert not _MOCK.search("cannot pickle 'MockTransport' object")


def test_silent_when_clean_or_off(run, pytester):
    clean = run(
        "def test_a():\n    with raises(lib.Good): raise lib.Good('x')\n\ndef test_b():\n    with raises(ValueError): int('x')"
    )
    assert (
        "pickleproof"
        not in clean.stdout.str().split("test session starts")[1].split("collected")[1]
    )
    assert "lib.Broken" not in run(FORMS["with"], "--pickleproof=off").stdout.str()
    assert "lib.Broken" not in pytester.runpytest_subprocess().stdout.str()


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
    assert "pytest_plugin.py" not in result.stdout.str()
