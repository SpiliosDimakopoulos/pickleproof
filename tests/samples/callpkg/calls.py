import callpkg
from callpkg import ModuleAlias as Renamed
from callpkg import OnlySeven, Rebound, SecondOnly, Unhashable, WithExtra, WrongCall


def certain():
    from . import LocalAlias as Local

    callpkg.Direct(code=404)
    Local(code=404)
    Renamed(code=len("abc"))
    WithExtra(code=1, context="v")
    OnlySeven(code=404)
    SecondOnly(y=1)
    Unhashable(code=1)


def not_certain(api, Rebound=Rebound):
    api.OfAnother(code=404)
    Rebound(code=404)
    WrongCall(1, x=2, y=3)


Twice = callpkg.Keyword
if False:
    Twice(code=1)
Twice = callpkg.ReboundInModule


def outside(value=lambda: 0, other=[str(object=1)]):
    from callpkg import InDefault as str

    return str


def walrus(Walrus=None):
    [(Error := int) for _ in "a"]
    return Error(code=1)


def as_written():
    callpkg.Alias(code=1)
    callpkg.Order("x", z=1, a=2)
    callpkg.ChangesList("x", items=[])
    callpkg.Dots("x", marker=...)


from callpkg import Walrus as Error  # noqa: E402
