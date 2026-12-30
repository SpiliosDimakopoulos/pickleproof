"""The file with the known failures."""

from __future__ import annotations

from pathlib import Path


def read_baseline(path) -> set:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return {line.strip() for line in lines if line.strip() and not line.startswith("#")}


def write_baseline(path, keys) -> None:
    text = "# Known failures of pickleproof. Delete a line once its class is fixed.\n"
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    text += "".join(f"{key}\n" for key in sorted(keys))
    # The same bytes on Windows; write_text has `newline` only from Python 3.10 on.
    with open(path, "w", encoding="utf-8", newline="\n") as file:
        file.write(text)
