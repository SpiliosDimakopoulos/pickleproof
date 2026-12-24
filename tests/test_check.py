import badpkg
import pytest

from pickleproof import check
from pickleproof._build import build
from pickleproof._check import _SETS_TRACEBACK, CHANGED, CRASH, OK, REPLACED, UNSENDABLE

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
