"""Minimal .env loader (no third-party dependency).

Reads KEY=VALUE lines from the repository-root .env into os.environ. Variables
already set in the real environment win, and empty values are skipped so an
unfilled template line never shadows another credential source. Values are
never printed or logged.
"""

import os
from typing import Optional

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_env(path: Optional[str] = None) -> int:
    """Load the .env file; returns how many variables were set. A missing file is fine."""
    path = path or os.path.join(REPO_ROOT, ".env")
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return 0
    loaded = 0
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip().removeprefix("export ").strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and value and key not in os.environ:
            os.environ[key] = value
            loaded += 1
    return loaded
