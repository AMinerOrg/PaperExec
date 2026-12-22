"""Frozen W/S/R choices; no environment switches during a running experiment."""
import json
from pathlib import Path

NAMES = ("wait", "skills", "resume")


def selection(text):
    if text in {"all", "none"}:
        return {n: text == "all" for n in NAMES}
    aliases = dict(zip("WSR", NAMES))
    names = [aliases.get(p.strip(), p.strip()) for p in text.split(",")]
    if len(set(names)) != len(names) or set(names) - set(NAMES):
        raise ValueError("Use all, none, or unique comma-separated W,S,R")
    return {n: n in names for n in NAMES}


def policy():
    value = json.loads(Path(__file__).with_name("improvements.json").read_text())
    flags = value.get("improvements", {})
    if value.get("schema") != 1 or set(flags) != set(NAMES) or any(type(v) is not bool for v in flags.values()):
        raise ValueError("Invalid frozen W/S/R policy")
    return flags


def enabled(name):
    return policy()[name]
