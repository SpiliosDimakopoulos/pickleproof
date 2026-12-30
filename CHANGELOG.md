# Changelog

## 0.2.0

- The command also creates an exception the way the package's own code calls it. Before, it missed
  classes that only break when their arguments are passed as keywords, such as `fastapi.HTTPException`.
  Only calls whose class is certain count. Other classes that break this way are listed as a warning.
- A class left over from a module that failed to import is "not checked" and no longer a failure.
- A class that attrs or `dataclass(slots=True)` replaced with a copy is no longer mistaken for the copy.
- Folders without an `__init__.py` are checked too, also those that the package loads only when it needs
  them. The report says which tests, examples and vendored copies were left out.
- Up to Python 3.12 an exception whose `bool()` is false is reported as changed, because
  `Future.result()` returns None for it, and one whose `bool()` fails as a crash.
- Arguments annotated as `OSError` get one, and those annotated as a subclass mostly do too.
- `--strict` gives exit code 2 if a module does not import and no class fails.
- `--baseline` with a file that does not exist is an error. `--write-baseline` says what it saved.
- New answer "depends on what it carries", a warning: the class is fine with made-up arguments but keeps
  an object that may not pickle, such as a request or a callback. The attribute is named.
- The pytest plugin keeps a copy of an exception without its traceback until the end of the test, and
  builtin exceptions not at all. Before, a test that expects an object to be freed could fail.
- When a check itself fails, the pytest plugin says so instead of leaving the class out.
- From Python 3.12 the plugin also sees exceptions that the tests catch with `except` or a helper.
- New answer "arrives as another class": pickling turned the exception into another one, so an `except`
  for it in the parent misses it. It is a failure, exit code 1; before, it was a "changed" warning.
- `--strict` also gives exit code 2 for classes that could not be checked, unless the baseline has them.
- "Depends on what it carries" leaves out an optional argument that the package's own calls never pass,
  and names the attribute, not the parameter, of what arrives in `**kwargs`.
- "Depends on what it carries" also names an exception of the package that is kept in another one, if it
  fails or keeps an object itself, also when the constructor says `msg: str` and the package passes an
  exception anyway. The report counts the classes where the source does not show what they keep.
- "Depends on what it carries" knows names that a module imports only for the type checker, so a new name
  for `str` is no object. Arguments like `*nodes` are named by the attribute that keeps them.
  A function or generator that the package passes as `name: str` is named too.
  A class whose method for pickle does nothing but raise, such as a socket or an open file, is an object,
  and so is one written in C or Cython that pickle refuses.
- A value whose class is made anew by a function, such as a lazy text of Django, is no longer a change.
- `--write-baseline` writes the same bytes on Windows.
- Dict keys that compare by identity are no longer reported as a change.
- More classes can be created: those that want bytes, a list of exceptions, or a number before `*args`.
- When pytest takes the folder of the tests as its root, for example because of a `tests/pytest.ini`, the
  plugin finds the project above it. Before, `fail` took the project's own classes for a dependency's.
- The plugin prints one line when it found nothing, and says so when it saw no exception at all.
- A package with an object that loads itself when it is looked at, such as the settings of Django, no
  longer ends the check, and no module is blamed for it.
- A class whose own module loaded before the package around it failed to import is checked. The report
  names these packages, the libraries they miss, and the extra that installs them.
- The plugin no longer calls functions of `os` while a test runs, and an error in it stays in it. Before, a
  test that patches `os.path.realpath` and catches an exception could run without end and use up all memory.
  One that patches `logging.disable` no longer ends the run with an internal error.
- An exception that follows its argument from parent to parent no longer hangs the command. The object
  made up for that argument had a parent without end, which also ate memory (`tensorboard`).
- New warning for modules that only the main thread can import. A pool unpickles in another thread, so it
  breaks on their exceptions if the parent has not imported the module before.
- Two classes that go by the same name are told apart. Before, only one of them was checked, and the proof
  in a real pool could raise the other one (`reductoai`). The report says where such a class is.
- A test that loads a module again no longer makes `fail` blame the old copies of its exceptions.
- For a project that is tested as an installed copy, classes in its own installed tests are left out, and
  other packages of the same namespace, such as `google`, are dependencies.
- The command no longer reads all installed distributions when no import failed, which could take long.
- A class that passes on a part of its argument, as in `super().__init__(response.message)`, is made
  again with a text there, or with the value that the annotation promises. Before, a made-up object
  stood there and hid that the class cannot be rebuilt from it.
- An argument annotated as a `Response` or `Request` of another library no longer gets that of httpx or
  requests, and a made-up response of requests has its request and a status.
- Where nothing else works, a made-up object has the parts that its class names, as text and numbers.
- The pytest plugin loads nothing of its own while it is off, and never the module of the process pool
  before the tests. With eventlet, tests that start a pool could stand still.
- "Depends on what it carries" knows an enum by the source of a module that could not be loaded, and an
  exception or a plain value by the `isinstance` around the call.

## 0.1.0

First release: the `pickleproof` command, the pytest plugin and `pickleproof.check`.
