"""Load simple KEY=value assignments without executing shell code."""

import os
from pathlib import Path
import re
import shlex


def load_env(path=Path(".env")):
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return

    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)", line)
        if match is None:
            raise ValueError(f"Invalid .env assignment on line {number}.")
        name, raw = match.groups()
        try:
            parts = shlex.split(raw, comments=True)
        except ValueError:
            raise ValueError(f"Invalid .env value on line {number}.") from None
        if len(parts) > 1:
            raise ValueError(f"Quote the .env value on line {number}.")
        os.environ.setdefault(name, parts[0] if parts else "")
