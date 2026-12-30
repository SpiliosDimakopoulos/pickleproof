"""Checks the exceptions that a test suite catches with `pytest.raises` or `assertRaises`.

From Python 3.12 also those that a file of the tests catches in another way, such as `except`.

Off by default. `--pickleproof=report`, or `pickleproof = report` in the ini file, lists the findings
after the run; with `fail` an exception of the project that breaks a pool, cannot be sent or
arrives as another class also fails it.

pytest loads this file in every run where pickleproof is installed, before the tests. So it imports
nothing of its own until it is on: a library such as eventlet replaces parts of Python when the tests
start, and a module that was loaded before keeps the old parts.
"""

from __future__ import annotations

import pytest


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
        from ._watcher import Watcher

        config.pluginmanager.register(Watcher(config, mode), "pickleproof-watcher")
