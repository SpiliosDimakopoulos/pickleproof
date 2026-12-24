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
groq: 16 exception classes. 2 fine, 14 crash, 0 cannot be sent, 0 changed, 0 not checked.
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
with made-up arguments, passed in the ways its signature allows and the package's own code uses. "Cannot be sent" means that the worker fails to pickle the exception, so a
pickling error arrives instead. "Changed" means that it arrives with a different message or without
some of its data; this is only a warning. Classes it could not create are listed as "not checked".

The exit code is 1 if a class crashes or cannot be sent. To start using it in CI on a package that
already has some, save them first and only new ones will count:

    pickleproof mypackage --write-baseline pickleproof.txt
    pickleproof mypackage --baseline pickleproof.txt

## Checking the errors in your tests

pickleproof is also a pytest plugin. It is off until you ask for it:

    pytest --pickleproof=report

It then checks the exceptions your tests catch with `pytest.raises` or `assertRaises` and lists the
bad ones after the run. The check comes after each test and runs the constructor of the exception
once more, which a fixture that counts such calls would notice. To make the run fail:

```ini
[pytest]
pickleproof = fail
pickleproof_baseline = pickleproof.txt
```

The baseline is optional and is written by `pytest --pickleproof-write-baseline=pickleproof.txt`.
Classes that the run did not see keep their line.

The plugin sees fewer classes than the command, but with real contents. An exception that keeps an
open connection or a lock is only found this way. Its report names the attributes that changed but
leaves out their values.

A single exception can be checked with `pickleproof.check(exc).ok`.

## Limits

The command imports the package, so do not run it on code you do not trust. It leaves out tests,
examples, benchmarks and vendored code, and folders without an `__init__.py` that the package does not
import. It does not see classes created at run time or in modules that fail to import. Those modules
are listed but do not change the exit code.

"Fine" from the command means fine with made-up arguments. It cannot show a fault that comes from
what a real exception holds, such as a connection, a request or a local function. Use the pytest
plugin for that, on tests that raise the exception for real.

The suggested fix was tried on the listed classes, not on subclasses defined elsewhere. Read it
before using it.

[benchmark](https://github.com/SpiliosDimakopoulos/pickleproof/tree/main/benchmark) has the results
for 51 packages, checked against real process pools, and a comparison with flake8-bugbear's B042.

## License

MIT
