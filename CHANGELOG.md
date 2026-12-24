# Changelog

## 0.1.1

- The command also creates an exception the way the package's own code calls it. Before, it missed
  classes that only break when their arguments are passed as keywords, such as `fastapi.HTTPException`.
  Classes that break this way but are not called like that in the package are listed as a warning.
- A class left over from a module that failed to import is "not checked" and no longer a failure.
- Folders without an `__init__.py` are checked if the package imports something from them.
- An exception whose `bool()` is false is reported as changed: `Future.result()` returns None for it.
- Arguments annotated as `OSError` get one.

## 0.1.0

First release: the `pickleproof` command, the pytest plugin and `pickleproof.check`.
