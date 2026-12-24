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
