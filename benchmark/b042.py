"""Add what flake8-bugbear's B042 says to a table written by run.py.

    python benchmark/b042.py results.tsv PACKAGE...

A class is "flagged" if the warning is on the class and "inherited" if it is on the class whose
__init__ it uses. Needs flake8 and flake8-bugbear in the same environment as the packages.
"""

import ast
import csv
import importlib.util
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

from run import locate

EXCEPTION_BASE = re.compile(
    r"Exception|Error|Warning|StopIteration|StopAsyncIteration|KeyboardInterrupt|SystemExit"
    r"|GeneratorExit|ExceptionGroup"
)
BLOCKS = (ast.If, ast.Try, ast.With, ast.FunctionDef, ast.AsyncFunctionDef, ast.ExceptHandler)


def classes(tree, prefix=""):
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.ClassDef):
            yield prefix + node.name, node
            yield from classes(node, f"{prefix}{node.name}.")
        elif isinstance(node, BLOCKS):
            yield from classes(node, prefix)


def has_exception(path):
    """B042 only looks at classes whose base has a name like an exception."""
    try:
        tree = ast.parse(path.read_text("utf-8", errors="replace"))
    except SyntaxError:
        return False
    return any(
        isinstance(node, ast.ClassDef)
        and any(EXCEPTION_BASE.search(ast.unparse(base)) for base in node.bases)
        for node in ast.walk(tree)
    )


def flagged(package):
    """Yield (module, class) for every class with a B042 warning."""
    spec = importlib.util.find_spec(package)
    folders = spec.submodule_search_locations  # a namespace package has no origin
    path = Path(folders[0] if folders else spec.origin)
    top = path.parents[package.count(".")]
    files = sorted(path.rglob("*.py")) if folders else [path]
    files = [str(path) for path in files if has_exception(path)]
    if not files:
        return
    command = [sys.executable, "-m", "flake8", "--isolated", "--select=B042", "--disable-noqa"]
    done = subprocess.run([*command, *files], capture_output=True, text=True, check=False)
    if done.stderr:
        sys.exit(done.stderr)
    lines = {}
    for path, line in re.findall(r"^(.+):(\d+):\d+: B042", done.stdout, re.M):
        lines.setdefault(path, []).append(int(line))
    for path, numbers in lines.items():
        module = ".".join(Path(path).relative_to(top).with_suffix("").parts)
        found = list(classes(ast.parse(Path(path).read_text("utf-8"))))
        for number in numbers:
            around = [(n.lineno, name) for name, n in found if n.lineno <= number <= n.end_lineno]
            if around:
                yield module.removesuffix(".__init__"), max(around)[1]


def init_owner(name):
    owner = next(base for base in locate(name).__mro__ if "__init__" in vars(base))
    return f"{owner.__module__}.{owner.__qualname__}"


def main():
    target, packages = sys.argv[1], sys.argv[2:]
    with open(target, encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file, delimiter="\t"))
    names = {row["cls"] for row in rows}
    hits = set()
    for package in packages:
        for module, name in flagged(package):
            full = f"{module}.{name}"
            # Some packages rename the module of a class: groq._exceptions.X calls itself groq.X.
            hits |= {full} & names or {
                known
                for known in names
                if known.endswith(f".{name}") and full.startswith(known.removesuffix(name))
            }
    for row in rows:
        row["B042"] = "flagged" if row["cls"] in hits else ""
        if not row["B042"] and init_owner(row["cls"]) in hits:
            row["B042"] = "inherited"
    with open(target, "w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, list(rows[0]), delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    for pair, number in sorted(Counter((r["B042"], r["real pool"]) for r in rows).items()):
        print(f"{pair[0]:12} {pair[1]:10} {number}")


if __name__ == "__main__":
    main()
