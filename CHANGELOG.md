# Changelog

## 0.1.1

- The command also creates an exception the way the package's own code calls it. Before, it missed
  classes that only break when their arguments are passed as keywords, such as `fastapi.HTTPException`.
  Only calls whose class is certain count. Other classes that break this way are listed as a warning.
- A class left over from a module that failed to import is "not checked" and no longer a failure.
- A class that attrs or `dataclass(slots=True)` replaced with a copy is no longer mistaken for the copy.
- Folders without an `__init__.py` are checked if the package imports something from them.
- Up to Python 3.12 an exception whose `bool()` is false is reported as changed, because
  `Future.result()` returns None for it, and one whose `bool()` fails as a crash.
- Arguments annotated as `OSError` get one, and those annotated as a subclass mostly do too.
- `--strict` gives exit code 2 if a module does not import and no class fails.
- `--baseline` with a file that does not exist is an error. `--write-baseline` says what it saved.
- New answer "depends on what it carries", a warning: the class is fine with made-up arguments but keeps
  an object that may not pickle, such as a request or a callback. The attribute is named.
- The pytest plugin keeps a copy of an exception without its traceback until the end of the test, and
  builtin exceptions not at all. Before, a test that expects an object to be freed could fail.
- From Python 3.12 the plugin also sees exceptions that the tests catch with `except` or a helper.
- The plugin prints one line when it found nothing, and says so when it saw no exception at all.

## 0.1.0

First release: the `pickleproof` command, the pytest plugin and `pickleproof.check`.
