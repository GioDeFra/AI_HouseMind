"""Repository checks run by CI: data, secrets and notebook outputs.

Run from the repository root: python .github/scripts/check_repo.py
"""

import json
import re
import subprocess
import sys
from pathlib import Path

MAX_MB = 50

# Paths that must never be committed
FORBIDDEN_PREFIXES = ("data/", "documents/Pecan/")

# Values that look like real secrets
SECRET_PATTERNS = [
    re.compile(r"^[ \t]*(HA_TOKEN|LLM_API_KEY)[ \t]*=[ \t]*[^\s#]+", re.MULTILINE),  # filled-in .env keys
    re.compile(r"eyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]{10,}"),  # JWT, e.g. Home Assistant tokens
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),  # LLM API keys
]

# Notebooks that read licensed data may only show tables in cells tagged as aggregates
LICENSED_DATA = re.compile(r"Pecan", re.IGNORECASE)
AGGREGATE_TAG = "aggregate-only"

# Folder of the discarded attempts, one subfolder per block
EXPERIMENTS = "notebooks/experiments"

# Absolute paths of one machine (Linux, macOS, Windows): notebooks must run anywhere
LOCAL_PATH = re.compile(r"/home/\w|/Users/\w|[A-Za-z]:\\\\?Users\\")


def tracked_files():
    out = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True).stdout
    return [Path(p) for p in out.decode().split("\0") if p]


def has_table(output):
    data = output.get("data", {})
    return "<table" in "".join(data.get("text/html", ""))


def check_notebook(path, errors):
    try:
        nb = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        errors.append(f"{path}: not a valid notebook ({e})")
        return

    code_cells = [c for c in nb.get("cells", []) if c.get("cell_type") == "code"]

    for i, cell in enumerate(code_cells, 1):
        if any(o.get("output_type") == "error" for o in cell.get("outputs", [])):
            errors.append(f"{path}: code cell {i} ended with an error; fix it and run the notebook again")
        if LOCAL_PATH.search("".join(cell.get("source", ""))):
            errors.append(f"{path}: code cell {i} uses an absolute local path; use a path relative to the repository")

    # Saved outputs must come from one run from top to bottom (a notebook without outputs is fine).
    # Discarded attempts (notebooks/experiments/<block>/) may be trained over several sessions, e.g. on a GPU machine.
    attempt = path.parent.parent.as_posix() == EXPERIMENTS
    counts = [c.get("execution_count") for c in code_cells if "".join(c.get("source", "")).strip()]
    if not attempt and any(n is not None for n in counts) and counts != list(range(1, len(counts) + 1)):
        errors.append(
            f"{path}: cells were not run in order from the top (execution counts {counts}); "
            "restart the kernel and run all cells, or clear all outputs"
        )

    if not any(LICENSED_DATA.search("".join(c.get("source", ""))) for c in code_cells):
        return
    for i, cell in enumerate(code_cells, 1):
        tags = cell.get("metadata", {}).get("tags", [])
        if AGGREGATE_TAG not in tags and any(has_table(o) for o in cell.get("outputs", [])):
            errors.append(
                f"{path}: code cell {i} shows a table in a notebook that reads licensed data; "
                f"clear the output or, if it holds only aggregates, tag the cell '{AGGREGATE_TAG}'"
            )


def main():
    errors = []
    for path in tracked_files():
        name = path.as_posix()
        if not path.is_file():
            continue

        if name.startswith(FORBIDDEN_PREFIXES) or path.name == ".env":
            errors.append(f"{name}: must not be committed")
            continue

        size_mb = path.stat().st_size / 1_000_000
        if size_mb > MAX_MB:
            errors.append(f"{name}: {size_mb:.0f} MB, limit is {MAX_MB} MB")

        if path.suffix == ".ipynb":
            check_notebook(path, errors)

        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # binary file
        if any(p.search(text) for p in SECRET_PATTERNS):
            errors.append(f"{name}: looks like it contains a secret")

    for e in errors:
        print(f"::error::{e}")
    print(f"{len(errors)} problem(s) found" if errors else "All repository checks passed")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
