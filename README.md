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
8 of the ways the package's own code calls it with keywords. It then gives one of these answers:

| Answer | What happens to the exception | Exit code |
|---|---|---|
| fine | It arrives as it was sent. | 0 |
| depends on what it carries | It is fine with made-up arguments, but keeps an object that may not pickle, such as a request, a connection or a callback. | 0 |
| changed | It arrives with a different message or without some of its data. | 0 |
| crash | It breaks the pool. | 1 |
| cannot be sent | The worker fails to pickle it, so a pickling error arrives instead. | 1 |
| arrives as another class | An `except` for it in the parent does not catch it, because pickling turned it into its parent class, for example. | 1 |
| not checked | The class could not be created. | 0, or 2 with `--strict` |

For "depends on what it carries" the report names the attribute and what shows it: an annotation, how
the class uses the argument, or what the package's own code passes to it or sets on it. The object can
also be another exception of the package, if that one fails or keeps such an object. Not every place that
raises the class has to fill the attribute. A test that raises the exception for real gives the answer,
with the pytest plugin below.

Some modules can only be imported in the main thread, for example because they install a signal handler.
A pool unpickles in a thread of its own. If the parent has not imported such a module by then, the pool
breaks or hangs, even for an exception that is fine. The command lists these modules as a warning; import
them in the parent before you start the pool. With `--no-proof` they are not looked for.

The exit code is also 2 if the check could not finish. A module that does not import only counts with
`--strict`, which then gives 2. If there is also a class with exit code 1 in the table, the exit code is 1.

`--json FILE` writes everything it found. `classes` has one entry per class, with `cls`, `outcome`
(`ok`, `depends`, `crash`, `unsendable`, `replaced`, `changed`, `not checked` or `not confirmed`), `error` and,
if it could be created, `how`. A class that fails also has `fix_on`. If the name of a class leads to
another class or to nothing, `found_as` is where it is, and `calls_itself` the name it gives if `cls` is not that. `carries` names what the class
keeps, and `unsure` the attributes for which nothing in the source shows the type; the printed
report only counts them, and `--all` lists them. `failed_imports` has the modules that did not import,
`left_out` those that were not tried and `main_thread_only` those that only the main thread can import,
each with the reason.

## In CI

The package and everything it imports must be installed first. A workflow for GitHub Actions:

```yaml
name: pickleproof
on: [push, pull_request]
permissions:
  contents: read
jobs:
  exceptions:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: actions/setup-python@v7
        with:
          python-version: "3.12"
      - run: pip install .
      - run: pip install pickleproof==0.2.0
      - run: pickleproof mypackage
```

`mypackage` is the name you import. If you already have a job that installs the package, put the last two
lines at its end instead. Pin the version, because a new one may find more than the one before.

If the package already has such classes, save them once on your own machine and commit the file:

    pickleproof mypackage --write-baseline pickleproof.txt

In CI use this line instead of the last one above. Then only new ones fail the job:

    pickleproof mypackage --baseline pickleproof.txt

The path counts from the folder in which you run the command. If the file is not there, the exit code is 2.

The file has one line for each class: its full name, the answer and the type of the error.

    mypackage.errors.ApiError crash TypeError

A failure is known only if all three are the same. So a class that you rename, move to another module
or that starts to fail in another way counts as new, and a line that no longer fits anything is ignored.
Delete a line when the class is fixed, or it stays allowed to break again. Write the file again when you
update pickleproof. It can be written on Windows and used on Linux.

With `--strict` the job also fails for classes that are "not checked" and for modules that do not
import. Use it if everything in the package can be imported in CI. Leave it out if some modules need
an optional dependency or another system. If you use it, put it on both commands: with
`--write-baseline` it also saves the classes that are "not checked" today. Modules that do not import
cannot be saved: no file is written until they do.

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
Run that once, in the folder of your pytest configuration, because `pickleproof_baseline` counts from
there. If the file is missing, every known class fails the run again.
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
