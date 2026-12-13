"""Reads `DIRECTORY_MAP_FILE` (the rules are in `app/policy/directory.py`)."""

from pathlib import Path

import yaml

from app.policy import DirectoryMap, parse_directory_map


def load_directory_map(path: Path) -> DirectoryMap:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"DIRECTORY_MAP_FILE cannot be read: {type(exc).__name__}") from exc
    return parse_directory_map(data)
