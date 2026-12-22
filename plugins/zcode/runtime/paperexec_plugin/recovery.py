"""Shared task recovery settings exposed by the ZCode CLI."""
from __future__ import annotations

import json
from pathlib import Path

CONTROL = ".reprostate/plugin/recovery-control.json"


def load_policy():
    return json.loads(Path(__file__).with_name("recovery.json").read_text(encoding='utf-8'))
