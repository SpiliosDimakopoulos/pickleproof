import json
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from pickleproof import _run, cli
from pickleproof._audit import check_class
from pickleproof._check import _SETS_TRACEBACK, _TESTS_TRUTH
from pickleproof.cli import main


@pytest.fixture(scope="module")
def rows():
    result = _run.audit("badpkg")
    assert result["error"] is None
    assert list(result["failed_imports"]) == ["badpkg.broken"]
    return {row["cls"].rpartition(".")[2]: row for row in result["classes"]}


def test_every_class_is_accounted_for(rows):
    assert {name: row["outcome"] for name, row in rows.items()} == {
        "Base": "ok", "Fine": "ok", "FineWithArgs": "ok", "Deep": "ok",
        "Crash": "crash", "CrashChild": "crash", "NeedsNode": "depends", "Format": "crash",
        "FromNew": "ok", "OsCrash": "crash", "HoldsLock": "unsendable",
        "Prefix": "changed", "LosesOptional": "changed", "Slotted": "changed",
        "DropsConnection": "changed", "Rebuilt": "replaced", "BytesOnly": "ok", "NumberFirst": "ok",
        "Refuses": "not checked", "Nested": "crash",
        "Immutable": "crash" if _SETS_TRACEBACK else "ok", "Frozen": "crash" if _SETS_TRACEBACK else "ok",
        "Shop": "ok", "ShopCrash": "crash", "ShopFine": "ok",
        "Loose": "ok", "Aside": "crash", "FarAside": "ok", "LeftBehind": "not checked", "Many": "changed" if _TESTS_TRUTH else "ok",
        "ByKeyword": "crash", "ByKeywordUnused": "ok",
    }  # fmt: skip


def test_what_was_left_out_is_said():
    left_out = _run.audit("badpkg")["left_out"]
    assert set(left_out) == {"badpkg.examples", "badpkg.no-name"}
    assert "no `import`" in left_out["badpkg.no-name"]


def test_fix_is_offered_only_where_it_works(rows):
    assert rows["CrashChild"]["fix_on"] == "badpkg.Base"
    assert rows["Prefix"]["fix_on"] == "badpkg.Prefix"
    assert rows["HoldsLock"]["fix_on"] is None and "lock" in rows["HoldsLock"]["why"]
    assert rows["Slotted"]["fix_on"] is None
    assert rows["Rebuilt"]["fix_on"] == "badpkg.Rebuilt"
    if _SETS_TRACEBACK:
        assert (rows["Immutable"]["fix_on"], rows["Immutable"]["fix_kind"]) == (
            "badpkg.Refusing",
            "setattr",
        )
        assert "frozen=True" in rows["Frozen"]["why"]
    assert rows["ShopCrash"]["fix_on"] == "badpkg.ShopCrash"  # on Shop it would harm ShopFine


def test_keywords_as_the_package_calls_it(rows):
    assert rows["ByKeyword"]["how"] == "called (code=7, detail='v')"
    assert rows["ByKeyword"]["fix_on"] == "badpkg.ByKeyword"
    assert rows["ByKeywordUnused"]["by_keyword"] == "crash"
    proof = _run.prove([rows["ByKeyword"], {**rows["Many"], "how": "required"}])
    assert proof["badpkg.ByKeyword"]["proof"] == "breaks the pool"
    lost = "is dropped: the caller gets None"
    assert proof["badpkg.Many"]["proof"] == (lost if _TESTS_TRUTH else "arrives")


def test_only_calls_that_are_certain_count():
    result = _run.audit("callpkg")
    assert result["error"] is None and result["calls_cut_at"] is None
    rows = {row["cls"].rpartition(".")[2]: row for row in result["classes"]}
    assert {name: row["outcome"] for name, row in rows.items()} == {
        "Keyword": "ok", "Direct": "crash", "LocalAlias": "crash", "ModuleAlias": "crash",
        "WithExtra": "crash", "Latin": "crash", "OfAnother": "ok", "Rebound": "ok",
        "InTests": "ok", "OnlySeven": "ok", "WrongCall": "ok", "SecondOnly": "unsendable",
        "Unhashable": "unsendable", "BoolFails": "crash" if _TESTS_TRUTH else "ok",
        "WantsFileError": "ok", "ReboundInModule": "ok", "InDefault": "ok", "Walrus": "ok",
        "ByModuleAlias": "crash", "Order": "ok", "ChangesList": "ok", "Dots": "crash",
        "Copied": "ok",
    }  # fmt: skip
    assert rows["ModuleAlias"]["how"] == "called (code=...)"
    assert {name for name, row in rows.items() if row.get("by_keyword")} == {
        "Keyword", "OfAnother", "Rebound", "InTests", "OnlySeven", "WrongCall",
        "ReboundInModule", "InDefault", "Walrus",
    }  # fmt: skip
    faults = [rows[name] for name in ("SecondOnly", "Unhashable", "BoolFails")]
    proofs = {k.rpartition(".")[2]: v["proof"] for k, v in _run.prove(faults).items()}
    assert proofs == {
        "SecondOnly": "arrives as TypeError",
        "Unhashable": "arrives as TypeError",
        "BoolFails": "breaks the pool" if _TESTS_TRUTH else "arrives",
    }


def test_real_pool_agrees(rows):
    chosen = [
        rows[n]
        for n in ("Fine", "Nested", "Frozen", "Crash", "HoldsLock", "OsCrash", "Prefix", "Rebuilt")
    ]
    proofs = {
        k.rpartition(".")[2]: v["proof"]
        for k, v in _run.prove([{**r, "how": "required"} for r in chosen]).items()
    }
    assert proofs == {
        "Nested": "breaks the pool", "Frozen": "breaks the pool" if _SETS_TRACEBACK else "arrives",
        "Fine": "arrives", "Prefix": "arrives", "Crash": "breaks the pool", "OsCrash": "breaks the pool",
        "HoldsLock": "arrives as TypeError", "Rebuilt": "arrives as Base",
    }  # fmt: skip


def test_mp_pool_hangs():
    row = {"cls": "badpkg.Crash", "how": "required"}
    assert "hangs" in _run.prove([row], mp_pool=True)["badpkg.Crash"]["mp_pool"]


def test_a_hanging_and_a_dying_module_do_not_stop_the_audit():
    result = _run.audit("hangpkg", silence=6)
    assert result["error"] is None
    assert set(result["failed_imports"]) == {"hangpkg.a_sleeps", "hangpkg.b_dies"}
    rows = {row["cls"].rpartition(".")[2]: row for row in result["classes"]}
    assert set(rows) == {"Seen", "Later", "HangsWithFix"}
    assert rows["HangsWithFix"]["outcome"] == "crash"  # the verdict from before the hang


def test_invented_object_ends():
    """tensorboard: an argument that is made up has a parent, which has a parent, and so on."""
    result = _run.audit("chainpkg", silence=6)
    found = {row["cls"].rpartition(".")[2]: row for row in result["classes"]}
    assert not result["error"]
    assert found["Fine"]["outcome"] == "ok"
    assert found["OpError"]["outcome"] == "crash"
    assert "hung" not in found["LastPage"].get("error", "")
    assert found["Named"]["outcome"] == "crash"


@pytest.mark.skipif(not os.path.exists("/proc/self/statm"), reason="needs /proc")
def test_a_class_that_eats_the_memory_is_stopped(tmp_path, monkeypatch):
    (tmp_path / "eats.py").write_text(
        "class Fine(Exception): pass\n"
        "class Eats(Exception):\n"
        "    def __init__(self, text):\n"
        "        kept = []\n"
        "        while text: kept.append(bytearray(b'x' * 1_000_000))\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_run, "_GROWS", 300 << 20)
    result = _run.audit("eats", silence=50)
    found = {row["cls"]: row for row in result["classes"]}
    assert found["eats.Fine"]["outcome"] == "ok"
    assert found["eats.Eats"]["error"] == "hung, took the memory or killed the interpreter"
    assert result["seconds"] < 25


def test_the_working_directory_comes_first(tmp_path, monkeypatch):
    (tmp_path / "badpkg.py").write_text("class New(Exception): pass")
    monkeypatch.chdir(tmp_path)
    result = _run.audit("badpkg")
    assert [row["cls"] for row in result["classes"]] == ["badpkg.New"]
    assert str(tmp_path) in result["path"]


def test_command_and_baseline(tmp_path, capsys):
    baseline, data = tmp_path / "known.txt", tmp_path / "out.json"
    assert main(["badpkg", "--no-proof", "--json", str(data)]) == 1
    out = capsys.readouterr().out
    assert (
        "badpkg.Crash" in out
        and "2 not checked" in out
        and "badpkg.broken" in out
        and "def __reduce__" in out
    )
    assert len(json.loads(data.read_text())["classes"]) == 32
    with pytest.raises(SystemExit) as stop:
        main(["badpkg", "--no-proof", "--baseline", str(baseline)])
    assert stop.value.code == 2 and "no baseline at" in capsys.readouterr().err
    assert main(["badpkg", "--no-proof", "--write-baseline", str(baseline)]) == 0
    assert "known failures to" in capsys.readouterr().out
    assert main(["badpkg", "--no-proof", "--baseline", str(baseline)]) == 0
    assert main(["badpkg", "--no-proof", "--strict", "--baseline", str(baseline)]) == 2
    assert b"\r" not in baseline.read_bytes()
    kept = [line for line in baseline.read_text().splitlines() if "OsCrash" not in line]
    baseline.write_text("\n".join(kept))
    capsys.readouterr()
    assert main(["badpkg", "--no-proof", "--baseline", str(baseline)]) == 1
    assert "badpkg.OsCrash" in capsys.readouterr().out


def test_unknown_package(capsys):
    assert main(["no_such_package_here", "--no-proof"]) == 2
    out = capsys.readouterr().out
    assert "ModuleNotFoundError" in out and "0 exception" not in out


def test_an_incomplete_check_writes_no_baseline(tmp_path):
    baseline = tmp_path / "known.txt"
    assert main(["no_such_package_here", "--write-baseline", str(baseline)]) == 2
    assert main(["badpkg", "--no-proof", "--strict", "--write-baseline", str(baseline)]) == 2
    assert not baseline.exists()
    baseline.write_bytes(b"\xff\xfe")
    with pytest.raises(SystemExit) as stop:
        main(["badpkg", "--baseline", str(baseline)])
    assert stop.value.code == 2


def test_strict_counts_classes_that_were_not_checked(tmp_path, monkeypatch, capsys):
    source = "class Refuses(Exception):\n    def __init__(self, x):\n        raise ValueError(x)\n"
    (tmp_path / "refusing.py").write_text(source)
    monkeypatch.chdir(tmp_path)
    assert main(["refusing"]) == 0
    assert main(["refusing", "--strict"]) == 2
    assert "1 class not checked" in capsys.readouterr().out
    assert main(["refusing", "--strict", "--write-baseline", "known.txt"]) == 0
    assert "refusing.Refuses not checked" in (tmp_path / "known.txt").read_text()
    assert main(["refusing", "--strict", "--baseline", "known.txt"]) == 0


def test_what_an_exception_carries(capsys):
    result = _run.audit("carrypkg")
    assert result["error"] is None and not result["failed_imports"]
    rows = {row["cls"].rpartition(".")[2]: row for row in result["classes"]}
    assert {name: row["carries"] for name, row in rows.items() if row["carries"]} == {
        "Annotated": {"node": "of type Node"},
        "OnlyForTyping": {"request": "of type Request"},
        "Used": {"args (response)": "an object, its .status_code is used"},
        "FromSelf": {"args (owner)": "the Node itself"},
        "WithCallback": {"retry": "a function"},
        "SetOutside": {"connection": "the Node itself, set in carrypkg"},
        "SetLater": {"node": "the Node itself, set in carrypkg"},
        "NoInit": {"args": "of type Node"},
        "PassedOn": {"node": "of type Node"},
        "Loose": {"op": "of type Node"},
        "Cancelled": {"args": "Annotated, an exception that itself keeps an object"},
        "SaysText": {"args (message)": "Annotated, an exception that itself keeps an object"},
        "Caught": {"inner": "Annotated, an exception that itself keeps an object"},
        "Twice": {"inner": "Cancelled, an exception that itself keeps an object"},
        "NodeError": {"args (node)": "of type Node"},
        "ByName": {"inner": "NodeError, an exception that itself keeps an object"},
        "SetInHandler": {
            "first": "Annotated, an exception that itself keeps an object, set in carrypkg"
        },
    }
    assert {name for name, row in rows.items() if row["unsure"]} == {
        "NoEvidence", "LeftOut", "HoldsFine",
    }  # fmt: skip
    for row in rows.values():
        assert row["outcome"] == ("depends" if row["carries"] else "ok"), row
    assert main(["carrypkg", "--no-proof"]) == 0  # a warning, never a failure
    out = capsys.readouterr().out
    assert "6 fine, 17 depend on what they carry" in out
    assert "Of the fine ones, 3 keep something" in out
    assert "carrypkg.Annotated: node (of type Node)" in out


def test_names_of_other_modules_and_places_of_arguments():
    result = _run.audit("namespkg")
    assert result["error"] is None and not result["failed_imports"]
    rows = {row["cls"].rpartition(".")[2]: row for row in result["classes"]}
    assert {name: row["carries"] for name, row in rows.items() if row["carries"]} == {
        "Unloaded": {"keys": "of type Unheard"},
        "Quoted": {"node": "of type Node"},
        "AlwaysText": {"reason": "of type Node"},
        "SometimesNode": {"reason": "of type Node"},
        "NotAllRead": {"reason": "of type Node"},
        "FilledLater": {"nodes": "of type Node"},
        "Several": {"sources": "of type Node"},
        "Second": {"node": "of type Node"},
        "InArgs": {"args": "of type Node"},
        "SaysName": {"args (name)": "a function"},
        "Placed": {"node": "of type Node"},
        "Last": {"node": "of type Node"},
        "OnlyTwo": {"node": "of type Node"},
        "Counted": {"args": "of type Node"},
        "Filled": {"args": "of type Node"},
        "AfterText": {"nodes": "of type Node"},
        "FirstOnly": {"args": "of type Node"},
        "TwoPlaces": {"args": "of type Node"},
        "Stopped": {"node": "of type Node"},
        "KeepsData": {"data": "of type Data", "node": "of type Node"},
        "OneOfTwo": {"node": "of type Node"},
        "NeverThere": {"node": "of type Absent"},
        "StandIn": {"node": "of type Node"},
        "MadeByFunction": {
            "lock": "of type Lock",
            "other": "of type Lock",
            "then": "of type callable",
        },
        "MadeByModule": {"lock": "of type allocate_lock", "others": "of type allocate_lock"},
        "WrittenInC": {
            "view": "of type MappingProxyType",
            "rows": "of type Row",
            "shut": "of type Shut",
        },
        "MoreThanItsKeys": {"request": "of type Request"},
        "OneStepDown": {"context": "of type Context"},
        "SharedNumber": {"number": "of type Synchronized"},
        "OnlyAtTheStart": {
            "queue": "of type Queue",
            "other": "of type JoinableQueue",
            "pool": "of type ThreadPool",
        },
        "Refuses": {"link": "of type socket", "file": "of type TextIOWrapper"},
        "NotLoaded": {"record": "of type Record"},
        "Stopgaps": {
            "tried": "of type Node",
            "either": "of type Either",
            "late": "of type Late",
        },
    }


def test_an_object_that_only_keeps_plain_values_is_not_named():
    result = _run.audit("plainpkg")
    assert result["error"] is None and not result["failed_imports"]
    rows = {row["cls"].rpartition(".")[2]: row for row in result["classes"]}
    used = {
        "NotAwaited": {"data": "an object, its .id is used"},
        "NotTold": {"data": "an object, its .id is used"},
        "TwoValues": {"data": "an object, its .id is used"},
        "HasLock": {"data": "an object, its .holder is used"},
        "Rebound": {"data": "an object, its .fileno is used"},
        "Generator": {"data": "an object, its .gi_running is used"},
        "Changed": {"data": "an object, its .done is used"},
    }
    assert {name: row["carries"] for name, row in rows.items() if row["carries"]} == {
        "Named": {
            "untold": "of type Untold",
            "no_word": "of type NoWord",
            "any_thing": "of type AnyThing",
            "works": "of type Works",
            "later": "of type SetsLater",
            "inside": "of type SetsInside",
            "remembers": "of type Remembers",
            "keeps": "of type KeepsWorks",
            "itself": "of type Itself",
            "decorated": "of type SetsDecorated",
            "answers": "of type AnswersAll",
            "filled": "of type FilledIn",
            "told": "of type FilledInTold",
        },
        **used,
    }


def test_an_annotation_that_does_not_tell_all_hides_nothing():
    result = _run.audit("morepkg")
    assert result["error"] is None and not result["failed_imports"]
    rows = {row["cls"].rpartition(".")[2]: row for row in result["classes"]}
    assert {name: row["carries"] for name, row in rows.items() if row["carries"]} == {
        "Named": {
            "backend": "of type Backend",
            "batch": "of type Batch",
            "wrapped": "of type Wrapped",
        },
        "OfSession": {"data": "an object, its .id is used"},
        "OfRegistry": {"data": "an object, its .find_all is used"},
        "OfJob": {"job": "of type Job"},
    }


def test_what_the_fields_of_a_value_hold_is_looked_at_too():
    result = _run.audit("insidepkg")
    assert result["error"] is None and not result["failed_imports"]
    rows = {row["cls"].rpartition(".")[2]: row for row in result["classes"]}
    assert {name: row["carries"] for name, row in rows.items() if row["carries"]} == {
        "Named": {"batch": "of type Batch", "worker": "of type Worker"},
        "OfNested": {"data": "an object, its .id is used"},
        "OfLazy": {"data": "an object, its .id is used"},
        "OfSessions": {"data": "an object, its .id is used"},
    }


def test_an_enum_that_is_not_loaded_and_an_isinstance_settle_it():
    result = _run.audit("settledpkg")
    assert result["error"] is None
    rows = {row["cls"].rpartition(".")[2]: row for row in result["classes"]}
    assert {name: row["carries"] for name, row in rows.items() if row["carries"]} == {
        "OfHandle": {"handle": "of type Handle"},
        "IsOther": {"args": "an object, its .headers is used"},
        "OfMixed": {"mixed": "of type Mixed"},
        "OfTried": {"tried": "of type Tried"},
        "OfStarred": {"starred": "of type Starred"},
        "OfAssigned": {"assigned": "of type Assigned"},
        "OfWithStar": {"inside": "of type Inside"},
        "OfFaked": {"faked": "of type Faked"},
        "IsNarrow": {"args": "OfHandle, an exception that itself keeps an object"},
        "IsLambda": {"args": "an object, its .headers is used"},
        "IsSwapped": {"args": "an object, its .headers is used"},
        "IsReplaced": {"args": "an object, its .headers is used"},
        "IsCaught": {"args": "an object, its .headers is used"},
        "IsNamed": {"args": "an object, its .headers is used"},
        "IsMore": {"args": "an object, its .headers is used"},
    }
    assert not {"OfKind", "OfAliased", "IsText"} & {
        name for name, row in rows.items() if row["unsure"]
    }


@pytest.mark.skipif(sys.version_info < (3, 14), reason="annotations are read at once")
def test_an_annotation_that_is_not_imported_hides_nothing():
    result = _run.audit("latepkg")
    assert result["error"] is None and not result["failed_imports"]
    rows = {row["cls"].rpartition(".")[2]: row for row in result["classes"]}
    assert {name: row["carries"] for name, row in rows.items() if row["carries"]} == {
        "Named": {"keep": "of type Keep", "works": "of type Works", "faulty": "of type Faulty"},
        "Used": {"data": "an object, its .there is used"},
        "Later": {"data": "a function"},
    }


class Response:  # as that of requests: it pickles, and has no text for a reason yet
    reason = None


def test_a_response_need_not_be_that_of_requests(monkeypatch):
    import badpkg

    monkeypatch.setitem(sys.modules, "httpx", None)
    monkeypatch.setitem(sys.modules, "requests", SimpleNamespace(Response=Response))
    assert check_class(badpkg.BytesOnly)["outcome"] == "ok"


def test_a_lazy_object_does_not_end_the_audit():
    result = _run.audit("lazypkg")
    assert result["error"] is None and result["calls_cut_at"] is None
    assert list(result["failed_imports"]) == ["lazypkg.extra"]
    rows = {row["cls"]: row for row in result["classes"]}
    assert rows["lazypkg.errors.Coded"]["outcome"] == "ok"
    assert rows["lazypkg.errors.Coded"]["how"] == "required"


def test_a_class_whose_package_failed_after_it_loaded_is_checked(capsys):
    assert main(["lazypkg"]) == 1
    out = capsys.readouterr().out
    assert "lazypkg.extra.errors.LeftBehind" in out and "0 not checked" in out
    assert "in a real pool: breaks the pool" in out
    assert "2 classes of lazypkg.extra" in out
    assert "not installed: a_missing_library" in out


def test_such_a_class_is_delivered_if_it_is_fine():
    row = {"cls": "lazypkg.extra.errors.Whole", "module": "lazypkg.extra.errors", "how": "required"}
    assert _run.prove([{**row, "behind": "lazypkg.extra"}])[row["cls"]]["proof"] == "arrives"


def test_what_dies_after_the_imports_blames_no_module(tmp_path, monkeypatch):
    source = "import os, threading\n\nclass Meta(type):\n    @property\n    def __module__(cls):\n"
    source += "        os._exit(3)\n\nclass Kills(Exception, metaclass=Meta):\n    pass\n"
    (tmp_path / "dying").mkdir()
    (tmp_path / "dying" / "__init__.py").write_text("")
    (tmp_path / "dying" / "last.py").write_text(source)
    monkeypatch.chdir(tmp_path)
    result = _run.audit("dying")
    assert "stopped at the package's own calls" in result["error"]
    assert result["failed_imports"] == {}


def test_the_extra_that_brings_a_missing_library(monkeypatch):
    requires = [
        "werkzeug>=2",
        "py-parsing>=3; extra == 'all'",
        "docker; extra == 'all'",
        'py_parsing>=3; python_version > "3" and extra == "glue"',
        "docker; extra == 'glue'",
        "py-parsing; extra == 'a'",
    ]
    found = SimpleNamespace(metadata={"Name": "mo-to"}, requires=requires)
    monkeypatch.setattr(cli.metadata, "packages_distributions", lambda: {}, raising=False)
    monkeypatch.setattr(cli.metadata, "distribution", lambda name: found)
    none = "ModuleNotFoundError: No module named "
    failed = {"moto.glue": f"{none}'py_parsing'", "moto.x": f"{none}'docker'"}
    failed.update(
        {"moto.y": f"{none}'other'", "moto.z": f"{none}'yaml.gone'", "moto.w": f"{none}'json'"}
    )
    libraries, name = cli.missing({"package": "moto", "failed_imports": failed})
    assert name == "mo-to"
    if sys.version_info < (3, 10):  # it has no list of its own modules
        assert libraries.pop("json") is None
    assert libraries == {"py_parsing": "glue", "docker": "all", "other": None}


def test_no_search_when_nothing_is_missing(monkeypatch):
    asked = []
    monkeypatch.setattr(
        cli.metadata, "packages_distributions", lambda: asked.append(1), raising=False
    )
    assert cli.missing({"package": "moto", "failed_imports": {}}) == ({}, None)
    assert not asked


def test_a_module_that_only_the_main_thread_can_import(tmp_path, monkeypatch, capsys):
    """pex: the pool unpickles in a thread, and there the module of the exception refuses to load."""
    modules = ["threadpkg", *(f"threadpkg.{m}" for m in ("guarded", "later", "twice", "waits"))]
    found, cut = _run.only_in_main(modules, silence=6)
    assert cut is None
    assert set(found) == {*modules[1:]}
    assert found["threadpkg.later"] == "RuntimeError: must be initialized from the main thread"
    assert "hung" in found["threadpkg.waits"]

    whole = _run.only_in_main

    def short(modules, timeout, silence, stop):
        assert 15 <= silence <= 60
        return whole(modules, timeout, 6, stop)

    monkeypatch.setattr(_run, "only_in_main", short)
    data = tmp_path / "out.json"
    assert main(["threadpkg", "--json", str(data)]) == 0
    out = capsys.readouterr().out
    assert "5 fine" in out and "threadpkg.guarded (1 class): RuntimeError" in out
    assert json.loads(data.read_text())["main_thread_only"] == found
    assert main(["threadpkg", "--no-proof"]) == 0
    assert "main thread" not in capsys.readouterr().out


def test_a_module_that_fails_in_every_thread_is_not_named():
    assert _run.only_in_main(["badpkg", "badpkg.broken"]) == ({}, None)


def test_a_cut_keeps_the_modules_that_refused_before():
    found, cut = _run.only_in_main(["threadpkg.guarded", "threadpkg.waits"], timeout=5)
    assert found == {"threadpkg.guarded": "RuntimeError: must be initialized from the main thread"}
    assert cut == "threadpkg.waits"


def test_more_modules_than_a_command_line_holds():
    assert _run.only_in_main([f"threadpkg.none{i:0100}" for i in range(600)]) == ({}, None)


@pytest.mark.parametrize("main_thread, left", [(({}, "one"), []), (({"one": "no"}, "two"), [])])
def test_a_comparison_that_is_cut_accuses_nobody(monkeypatch, main_thread, left):
    thread = {"one": "no", "two": "no"}, None
    monkeypatch.setattr(
        _run, "_refused", lambda modules, thread_too, *_: thread if thread_too else main_thread
    )
    found, cut = _run.only_in_main(["one", "two"])
    assert (list(found), cut) == (left, main_thread[1])


def test_both_imports_are_cut(monkeypatch):
    """The list ends where the comparison was cut, or what comes after it is gone without a word."""
    thread = {"one": "no", "two": "no"}, "four"
    monkeypatch.setattr(
        _run, "_refused", lambda modules, thread_too, *_: thread if thread_too else ({}, "two")
    )
    found, cut = _run.only_in_main(["one", "two", "three", "four"], timeout=0)
    assert (list(found), cut) == (["one"], "two")


def test_a_child_that_never_stops_talking_meets_the_time_limit():
    def talk():
        for _ in range(400):
            time.sleep(0.02)
            yield '{"event": "import"}\n'

    child = SimpleNamespace(stdout=talk(), pid=os.getpid())
    started = time.monotonic()
    assert len(list(_run._lines(child, 60, started + 2))) > 2
    assert time.monotonic() - started < 6


def test_a_child_that_talks_faster_than_it_is_read():
    def talk():
        while not heard_enough.is_set():
            time.sleep(0.001)
            yield '{"event": "import"}\n'

    heard_enough = threading.Event()
    threading.Timer(8, heard_enough.set).start()
    child = SimpleNamespace(stdout=talk(), pid=os.getpid())
    for _ in _run._lines(child, 60, time.monotonic() + 0.2):
        time.sleep(0.01)
        if heard_enough.is_set():
            break
    ended = not heard_enough.is_set()
    heard_enough.set()
    assert ended


def test_a_child_that_does_not_read_its_long_list(monkeypatch):
    def deaf(*args, **more):
        return subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(25)"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            encoding="utf-8",
            start_new_session=True,
        )

    monkeypatch.setattr(_run, "_spawn", deaf)
    started = time.monotonic()
    modules = [f"a.module.with.a.long.name.{i:050}" for i in range(8000)]
    assert _run.only_in_main(modules, timeout=2) == ({}, modules[0])
    assert time.monotonic() - started < 20


def test_an_import_error_that_cannot_be_printed(tmp_path, monkeypatch):
    from pickleproof._threads import why_not

    (tmp_path / "unprintable.py").write_text(
        "class Bad(Exception):\n    def __str__(self):\n        return self.gone\n\nraise Bad()\n"
    )
    monkeypatch.syspath_prepend(tmp_path)
    assert why_not("unprintable") == "Bad"


def test_an_interrupt_does_not_wait_for_the_other_imports(monkeypatch):
    interrupted, whole = [], _run.only_in_main

    def interrupt(*args, **more):
        time.sleep(3)
        interrupted.append(time.monotonic())
        raise KeyboardInterrupt

    monkeypatch.setattr(_run, "prove", interrupt)
    monkeypatch.setattr(
        _run,
        "only_in_main",
        lambda modules, timeout, silence, stop: whole(modules, timeout, 60, stop),
    )
    with pytest.raises(KeyboardInterrupt):
        main(["threadpkg"])
    assert time.monotonic() - interrupted[0] < 30  # the module that waits would take 60


def test_the_real_pool_breaks_until_the_parent_has_the_module():
    from pickleproof._prove import in_executor

    job = "threadpkg.guarded.Refused", "threadpkg.guarded", "required"
    sys.modules.pop("threadpkg.guarded", None)
    assert in_executor(*job) == "breaks the pool"
    import threadpkg.guarded  # noqa: F401

    assert in_executor(*job) == "arrives"


def test_a_class_with_the_name_of_another_is_told_apart(capsys, tmp_path):
    assert main(["namepkg", "--json", str(tmp_path / "found.json")]) == 1
    result = json.loads((tmp_path / "found.json").read_text("utf-8"))
    rows = {row["cls"]: row for row in result["classes"]}
    assert {name: row["outcome"] for name, row in rows.items()} == {
        "namepkg.Public": "ok",
        "namepkg.errors._Back": "ok",
        "namepkg.errors._Private": "unsendable",
        "namepkg.errors.Elsewhere": "unsendable",
        "namepkg.errors.make.<locals>.Made": "unsendable",
        "namepkg.errors.Second": "unsendable",
    }  # fmt: skip
    proofs = {row["proof"] for row in rows.values() if row.get("proof")}
    assert proofs and proofs <= {
        "arrives as PicklingError",
        "arrives as AttributeError",
    }  # by the version of Python
    private = rows["namepkg.errors._Private"]
    assert private["calls_itself"] == "namepkg.Public"
    assert private["key"].startswith("namepkg.errors._Private unsendable ")
    assert rows["namepkg.errors.Elsewhere"]["found_as"] == "namepkg.errors._Renamed"
    assert "found_as" not in rows["namepkg.Public"]
    out = capsys.readouterr().out
    assert "namepkg.errors._Private (it calls itself namepkg.Public)" in out
    assert "namepkg.errors.Elsewhere (found as namepkg.errors._Renamed)" in out


def test_the_proof_takes_the_class_and_not_its_name():
    rows = {row["cls"]: row for row in _run.audit("namepkg")["classes"]}
    chosen = [rows["namepkg.Public"], rows["namepkg.errors._Back"]]
    assert {k: v["proof"] for k, v in _run.prove(chosen).items()} == {
        "namepkg.Public": "arrives",
        "namepkg.errors._Back": "arrives",
    }


def test_names_that_are_hard_to_follow(tmp_path, monkeypatch):
    (tmp_path / "hardpkg.py").write_text(
        """
def __getattr__(name):
    raise SystemExit(name)

class Gone(Exception): pass
class Lost(Exception): pass
Gone.__qualname__ = Lost.__qualname__ = "Nowhere"

class Public(Exception): pass
class Slot(Exception): pass
kept = Slot
class _P(Public): pass
_P.__qualname__ = "Public"
Slot = _P

def make():
    class Made(Exception): pass
    return Made
for i in range(3000):
    globals()[f"M{i}"] = make()
""",
        "utf-8",
    )
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join([str(tmp_path), os.environ.get("PYTHONPATH", "")])
    )
    from pickleproof._audit import package_classes, places
    import hardpkg

    started = time.monotonic()
    found = dict(package_classes("hardpkg", places("hardpkg")))
    assert time.monotonic() - started < 5
    assert found["hardpkg.Public"] is hardpkg.Public
    assert found["hardpkg.Slot"] is hardpkg.kept
    assert found["hardpkg.Slot (2)"] is hardpkg._P
    assert {hardpkg.Gone, hardpkg.Lost} <= set(found.values())
    assert len(found) == 3 + 2 + 3000


def test_a_module_that_hangs_in_the_parent_does_not_stop_the_proof(tmp_path, monkeypatch):
    (tmp_path / "stuckpkg.py").write_text(
        """
import threading, time

class Early(Exception): pass
if threading.current_thread() is not threading.main_thread():
    time.sleep(40)
""",
        "utf-8",
    )
    monkeypatch.syspath_prepend(tmp_path)
    from pickleproof import _prove

    monkeypatch.setattr(_prove, "_ONCE", 1)
    started = time.monotonic()
    for _ in range(2):  # from a thread, as the proof does it; the second class does not wait again
        job = threading.Thread(target=_prove._import_alone, args=("stuckpkg",))
        job.start()
        job.join()
    assert not _prove._is(TypeError(), "stuckpkg.Late", "stuckpkg")
    assert _prove._is(sys.modules["stuckpkg"].Early(), "stuckpkg.Early", "stuckpkg")
    assert time.monotonic() - started < 20
