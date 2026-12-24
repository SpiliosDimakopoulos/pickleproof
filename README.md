# pickleproof

Finds exceptions that cannot get back from a worker process.

When a `ProcessPoolExecutor` worker raises an exception, it is pickled, sent to the parent and
unpickled there. For a class like this one the last step fails, because pickle calls
`ApiError(message)` without `response`:

```python
class ApiError(Exception):
    def __init__(self, message, *, response):
        super().__init__(message)
        self.response = response
```

The executor then stops working. You get `BrokenProcessPool: A process in the process pool was
terminated abruptly` for every task still in it. The message of the `ApiError` is lost, and the only
trace of it is a `TypeError` about `__init__` further up in the traceback. With
`multiprocessing.Pool` the call never returns.

pickleproof lists such classes in a package, raises one of each kind in a real pool to confirm it,
and suggests a fix that it has tried on them.

## Install

    pip install pickleproof

It needs Python 3.9 or later and has no dependencies.

## Checking a package

This is groq 1.7.0, shortened:

```
$ pickleproof groq
groq: 16 exception classes. 2 fine, 0 depend on what they carry, 14 crash, 0 cannot be sent, 0 arrive as another class, 0 changed, 0 not checked.
94 modules imported from .venv/lib/python3.12/site-packages/groq, 0 failed. 11.2 s.

Crash: ProcessPoolExecutor breaks and multiprocessing.Pool may hang
  groq.APIStatusError
  groq.RateLimitError
      TypeError: APIStatusError.__init__() missing 2 required keyword-only arguments: 'response' and 'body'
      in a real pool, APIStatusError: breaks the pool

Suggested fix, tried on each class counted here:
  on groq.GroqError: fixes 13 classes

    def _rebuild(cls, args, state):
        exc = cls.__new__(cls, *args)
        exc.__dict__.update(state)
        return exc

    class GroqError(...):
        def __reduce__(self):
            return _rebuild, (type(self), self.args, self.__dict__)
```

The command imports the modules of the package in a child process and creates each exception class
with made-up arguments: once with those it requires, once with the optional ones as well, and in up to
8 of the ways the package's own code calls it with keywords. "Cannot be sent" means that the worker
fails to pickle the exception, so a pickling error arrives instead. "Arrives as another class" means
that an `except` for the class in the parent does not catch it, because pickling turned it into its
parent class, for example. "Changed" means that it arrives
with a different message or without some of its data; this is only a warning. Classes it could not
create are listed as "not checked".

"Depends on what it carries" is a warning too. The class is fine with made-up arguments, but it keeps
an object that may not pickle, such as a request, a connection or a callback. The line names the
attribute and what shows it: an annotation, how the class uses the argument, or what the package's
own code passes to it or sets on it. An exception of the package that fails or keeps an object itself
counts as such an object. A test that raises the exception for real gives the answer, with
the pytest plugin below.

The exit code is 1 if a class crashes, cannot be sent or arrives as another class, and 2 if the check
could not finish. Classes that are "not checked" and modules that do not import do not change it; with
`--strict` each of them gives 2, unless a class fails, which gives 1. To start using it in CI on
a package that already has some, save them first and only new ones will count:

    pickleproof mypackage --write-baseline pickleproof.txt
    pickleproof mypackage --baseline pickleproof.txt

To use `--strict`, put it on both commands: then the classes that are "not checked" today are saved too,
and without it on the first one they fail the second. A new version of
pickleproof may find more than the one before, so pin it in CI, for example `pickleproof==0.2.0`, and
write the file again when you update it.

`--json FILE` writes everything it found. `classes` has one entry per class, with `cls`, `outcome`
(`ok`, `depends`, `crash`, `unsendable`, `replaced`, `changed`, `not checked` or `not confirmed`), `error` and,
if it could be created, `how`. A class that fails also has `fix_on`. `carries` names what the class
keeps, and `unsure` the attributes for which nothing in the source shows the type; the printed
report only counts them, and `--all` lists them. `failed_imports` has the modules that did not import and
`left_out` those that were not tried, each with the reason.

## Checking the errors in your tests

pickleproof is also a pytest plugin. It is off until you ask for it:

    pytest --pickleproof=report

It then checks the exceptions your tests catch with `pytest.raises` or `assertRaises` and lists the
bad ones after the run. From Python 3.12 it also sees those that a file of the tests catches in
another way, such as `except` or a helper of your own; on older versions it does not. If it saw none
at all, it says so.

The check comes after each test and runs the constructor of the exception once more, which a fixture
that counts such calls would notice. Until then the plugin keeps a copy of the exception without its
traceback, so that the objects of the test are not kept alive. Those on the exception itself are, and
so is everything for the few it cannot copy, such as an `ExceptionGroup`. Builtin exceptions are not
checked and not kept. To make the run fail:

```ini
[pytest]
pickleproof = fail
pickleproof_baseline = pickleproof-tests.txt
```

The baseline is optional and is written by `pytest --pickleproof-write-baseline=pickleproof-tests.txt`.
Classes that the run did not see keep their line. Give it a file of its own: the command and the plugin
can see different faults in one class, and each would write over the lines of the other.

For CI start with the command, because it looks at every class. The plugin sees fewer classes, but
with real contents, so use it beside the command if your exceptions hold objects. One that keeps an
open connection or a lock that was passed in from outside is only found this way. Its report names the attributes that changed but
leaves out their values.

A single exception can be checked with `pickleproof.check(exc).ok`.

## Limits

The command imports the package, so do not run it on code you do not trust. It leaves out tests,
examples, benchmarks and vendored code, and says which. It does import folders without an `__init__.py`,
even those that the package never uses, so a script or a template in one of them runs or is listed as not
imported. It does not see classes created at run time or in modules that fail to import. Those modules
are listed but do not change the exit code.

"Fine" from the command means fine in the ways it tried, with made-up arguments, and that nothing in
the source shows an object that may not pickle. It can still miss one, for example if the argument has
no annotation and the call passes a variable, or if your own code passes a lock to it. The report counts
the classes where that is open. The pytest plugin looks at real exceptions.

It reads calls such as `ApiError(message, response=r)` from the package's code, but only where the
class is certain. It does not follow variables, `cls(...)` or `**options`, and it skips files over 2
MB. A value that is not written out in the call is made up. A class that breaks only when it is
called by keyword, without such a call in the package, is listed as a warning.

The suggested fix does not change how the class is called. It was tried on the listed classes, not on
subclasses defined elsewhere. Read it before using it.

[benchmark](https://github.com/SpiliosDimakopoulos/pickleproof/tree/main/benchmark) has the results
for 51 packages, checked against real process pools, and a comparison with flake8-bugbear's B042.

## License

MIT
