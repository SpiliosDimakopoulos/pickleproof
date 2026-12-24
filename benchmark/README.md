# Benchmark

Does pickleproof say the same as a real process pool? `run.py` takes the exception classes of 51
packages, raises each one in a `ProcessPoolExecutor` worker and compares what arrives with what was
sent. "Equal" means the same class, message, `args` and attributes, except that attributes other
than plain values, lists, tuples and dicts only need the same type. These are the results on Ubuntu
with Python 3.12 (2247 classes, listed in `results.tsv`):

| pickleproof | arrives equal | arrives changed | another exception arrives | breaks the pool | could not be created |
|---|---:|---:|---:|---:|---:|
| fine | 1692 | | | | |
| changed | | 352 | 1 | | |
| cannot be sent | | | 2 | | |
| crash | | | | 172 | |
| not checked | | | | 1 | 27 |

The two disagreements are `botocore.exceptions.EventStreamError`, which arrives as a `ClientError`,
and `azure.core.exceptions.ODataV4Error`, which pickleproof could not create.

pickleproof suggests a fix for 169 of the 172 crashes. With the fix applied, all 169 arrive equal.

## What this does not show

- `run.py` uses pickleproof's code to make up the constructor arguments. A class that only fails
  with arguments nobody thought of counts as fine on both sides.
- pickleproof was written while looking at the 47 packages in `packages.txt`. The four in
  `packages-heldout.txt` were kept for the end. All 50 crashes there were right, but 269 psycopg
  classes were called fine although they arrive changed. That was a bug in pickleproof. It is fixed
  in the version measured here, so psycopg no longer counts as held out.

## B042

flake8-bugbear's B042 looks for the same mistake in the source, without importing anything. Here is
what version 26.12.21 says about the same classes. "Inherited" means that the warning is on the
class whose `__init__` is used.

| | breaks the pool | arrives equal | arrives changed |
|---|---:|---:|---:|
| flagged | 93 | 193 | 26 |
| inherited | 28 | 528 | 272 |
| no warning | 52 | 971 | 54 |

Of the 193 that are flagged and arrive equal, 42 define `__reduce__`, themselves or in a base class.
In 72 of the others no `__init__` calls the one of `Exception`, so Python has kept all the
arguments. 78 have optional arguments, which pickle leaves out of the call before it restores the
attributes. The last one, `groq.APITimeoutError`, takes a single argument and gets the message in
its place. B042 also warns about `copy`, and it runs on code that cannot be imported, so the two are
useful together.

## Running it

Use a new environment with Python 3.12, from the root of the repository:

    pip install --no-deps -r benchmark/requirements.txt
    pip install --no-deps .
    python benchmark/run.py results.tsv $(cat benchmark/packages.txt benchmark/packages-heldout.txt)
    python benchmark/b042.py results.tsv $(cat benchmark/packages.txt benchmark/packages-heldout.txt)

It takes a few minutes on a GitHub runner, which is what the `benchmark` workflow does.
