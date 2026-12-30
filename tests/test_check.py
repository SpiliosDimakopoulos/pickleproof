import subprocess
import sys
import types

import badpkg
import pytest

from pickleproof import check
from pickleproof._build import build
from pickleproof._check import (
    _SETS_TRACEBACK,
    _TESTS_TRUTH,
    CHANGED,
    CRASH,
    OK,
    REPLACED,
    UNSENDABLE,
)

SECRET = "sk-very-secret"


@pytest.mark.parametrize("exc, outcome, detail", [
    (ValueError("v"), OK, ""),
    (OSError(2, "gone", "file"), OK, ""),
    (UnicodeDecodeError("utf-8", b"v", 0, 1, "v"), OK, ""),
    (badpkg.Fine("v"), OK, ""),
    (badpkg.FineWithArgs("v", 7), OK, ""),
    (badpkg.Crash("v", response=1), CRASH, "TypeError"),
    (badpkg.Frozen(7), CRASH if _SETS_TRACEBACK else OK, "FrozenInstanceError"),
    (badpkg.HoldsLock("v"), UNSENDABLE, "TypeError"),
    (badpkg.Prefix("v"), CHANGED, "message"),
    (badpkg.LosesOptional("v", hint="h"), CHANGED, "attribute hint"),
    (badpkg.Slotted("v", 7), CHANGED, "attribute code"),
    (badpkg.OsCrash("p", reason="r"), CRASH, "TypeError"),
    (badpkg.Rebuilt("v"), REPLACED, "Base"),
])  # fmt: skip
def test_outcomes(exc, outcome, detail):
    result = check(exc)
    assert result.outcome == outcome
    assert detail in (result.error_type, *result.changes, "")


def test_changes_name_the_attribute_but_not_its_value():
    result = check(badpkg.LosesOptional("v", hint=SECRET))
    assert SECRET not in str(result.changes) + result.key


def test_reduce_that_edits_the_exception():
    assert check(badpkg.DropsConnection("v", object())).changes == ["attribute connection"]


class Reduced(Exception):
    def __init__(self, *args, to):
        super().__init__(*args)
        self.to = to

    def __str__(self):
        return "always the same"

    def __reduce__(self):
        return self.to


def rebuild_without_args(to):
    return Reduced(to=to)


def test_lost_args_and_a_wrong_type():
    exc = Reduced("code", to=None)
    exc.to = (rebuild_without_args, (None,), {"to": None})
    assert "attribute args" in check(exc).changes
    # The executor sets __cause__ on whatever arrives, and a string refuses it.
    assert check(Reduced("code", to=(str, ("oops",)))).outcome == CRASH


class Key:  # compares by identity
    pass


def test_a_key_that_compares_by_identity_is_no_change():
    assert check(badpkg.Fine({Key(): ["a"], "b": 1})).ok


def made_by_a_function():
    class Lazy:
        def __reduce__(self):
            return made_by_a_function, ()

    return Lazy()


def test_a_class_that_a_function_makes_again_is_no_change():
    assert check(badpkg.Fine(made_by_a_function())).ok  # like a lazy text of Django


def test_cause_and_traceback_are_not_data():
    try:
        try:
            raise KeyError("a")
        except KeyError as err:
            raise badpkg.Fine("v") from err
    except badpkg.Fine as err:
        assert check(err).ok


@pytest.mark.parametrize(
    "name", ["Crash", "Format", "NeedsNode", "FromNew", "OsCrash", "HoldsLock"]
)
def test_builds_an_instance(name):
    how, exc = next(build(getattr(badpkg, name)))
    assert how == "required" and type(exc).__name__ == name


def test_optional_arguments_are_filled_second():
    built = dict(build(badpkg.LosesOptional))
    assert built["required"].hint is None
    assert built["optional"].hint == "value"


class Joined(Exception):
    def __init__(self, fields):
        super().__init__(", ".join(fields))


def test_a_joined_list_is_seen():
    assert check(dict(build(Joined))["required"]).changes == ["message"]


@pytest.mark.parametrize("name, outcome, why", [
    ("OwnResponse", CRASH, "'str' object has no attribute 'error_message'"),
    ("BadToken", CRASH, "missing 1 required keyword-only argument: 'token'"),
    ("Unsupported", CRASH, "'str' object has no attribute 'error_message'"),
    ("Untyped", CRASH, "'str' object has no attribute 'json'"),
    ("TextToo", OK, ""),
    ("KeepsNode", OK, ""),
    ("OwnReduce", OK, ""),
    ("KeepsFirst", OK, ""),
    ("TwoParts", CRASH, "TypeError"),
    ("Joined", CRASH, "'str' object has no attribute"),
    ("StepFailed", OK, ""),
    ("HoldsLazy", CRASH, "'str' object has no attribute 'lazy'"),
    ("OutputExists", OK, ""),
    ("Expired", OK, ""),
    ("TooMuch", OK, ""),
    ("HalfTooMuch", OK, ""),
    ("Wrapped", OK, ""),
    ("Said", CRASH, "'str' object has no attribute 'get_message'"),
])  # fmt: skip
def test_made_from_an_object(name, outcome, why):
    import objpkg

    results = [check(exc) for _, exc in build(getattr(objpkg, name))]
    assert results
    assert {r.outcome for r in results} == {outcome}
    assert all(why in f"{r.error_type}: {r.error}" for r in results)


def test_only_the_optional_argument_breaks_it():
    import objpkg

    found = {how: check(exc).outcome for how, exc in build(objpkg.OnlyOptional)}
    assert found == {"required": OK, "optional": CRASH}


def test_a_name_that_is_not_there_when_python_runs(monkeypatch):
    """From Python 3.14 the annotation of the method fails when it is read."""
    module = types.ModuleType("late")
    monkeypatch.setitem(sys.modules, "late", module)
    exec(
        "class Job:\n"
        "    if __import__('sys').version_info >= (3, 14):\n"
        "        def price(self) -> Money: ...\n"
        "class Failed(Exception):\n"
        "    def __init__(self, job: Job, code):\n"
        "        super().__init__(job.title)\n",
        vars(module),
    )
    assert [check(exc).outcome for _, exc in build(module.Failed)] == [CRASH]


def test_a_response_of_requests_has_its_request():
    requests = pytest.importorskip("requests")

    class NoReply(Exception):
        def __init__(self, response: requests.Response, *args):
            super().__init__(*args)
            self.response = response

        def __str__(self):
            return f"{self.response.request.method}: {self.response.status_code >= 400}"

    how, exc = next(build(NoReply))
    assert type(exc.response) is requests.Response
    assert str(exc) == "GET: True"


def test_what_the_pool_of_this_python_does():
    """_check.py knows it by the version, as it may not load the pool. This looks at the pool itself."""
    from concurrent.futures import Future
    from concurrent.futures.process import _ExceptionWithTraceback

    touched = []

    class Probe(Exception):
        def __setattr__(self, name, value):
            touched.append(name)

        def __bool__(self):
            return False

    _ExceptionWithTraceback(Probe(), None)
    assert ("__traceback__" in touched) == _SETS_TRACEBACK
    future = Future()
    future.set_exception(Probe())
    try:
        future.result(0)
    except Probe:
        assert not _TESTS_TRUTH
    else:
        assert _TESTS_TRUTH


def test_the_package_offers_only_what_it_says():
    import pickleproof

    assert pickleproof.check(ValueError("a")).ok and pickleproof.Result
    assert {"Result", "check"} <= set(dir(pickleproof))
    with pytest.raises(AttributeError):
        pickleproof.nothing


def test_loaded_while_a_test_has_patched_pickle():
    code = (
        "import pickle, pickleproof\nfrom unittest import mock\n"
        "with mock.patch('pickle.loads', side_effect=RuntimeError):\n"
        "    assert pickleproof.check(ValueError('a')).ok\n"
        "assert pickleproof.check(ValueError('a')).ok"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
