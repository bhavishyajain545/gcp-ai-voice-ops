"""Which agent release answers a turn.

Releases come from the LLMOps gate (project 7) as a ConfigMap mounted at RELEASE_DIR:
  stable.yaml     the release everyone gets
  canary.yaml     optional: a candidate under canary
  canary_weight   optional: share of turns for the canary, 0-100
The files are re-read when the ConfigMap changes (kubelet swaps the mount), so a promotion or a rollback needs no restart.
A turn can force a release (?release=stable|canary on the socket): the gate's canary probes use that to sample both.
"""
from __future__ import annotations

import os
import random
from pathlib import Path

import yaml

import agent

RELEASE_DIR = Path(os.environ.get("RELEASE_DIR", "/etc/voice-release"))
REQUIRED = {"id", "model", "system_prompt"}
_cache: dict = {"key": None, "stable": None, "canary": None, "weight": 0}


def _read(name: str) -> dict | None:
    p = RELEASE_DIR / name
    if not p.is_file():
        return None
    d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not REQUIRED <= set(d):
        raise ValueError(f"{name}: missing {sorted(REQUIRED - set(d))}")
    return {**agent.DEFAULT_RELEASE, **d}


def _load() -> None:
    files = [RELEASE_DIR / n for n in ("stable.yaml", "canary.yaml", "canary_weight")]
    key = tuple((str(f), f.stat().st_mtime_ns) if f.exists() else (str(f), 0) for f in files)
    if key == _cache["key"]:
        return
    try:
        stable = _read("stable.yaml") or agent.DEFAULT_RELEASE
        canary = _read("canary.yaml")
        w = (RELEASE_DIR / "canary_weight")
        weight = int(w.read_text().strip() or 0) if w.is_file() else 0
    except Exception as exc:  # a bad release file must never take the voice down: keep what we had
        print(f"release load failed, keeping the previous one: {exc}", flush=True)
        _cache["key"] = key
        return
    _cache.update(key=key, stable=stable, canary=canary, weight=max(0, min(100, weight)) if canary else 0)
    print(f"releases: stable={stable['id']} canary={canary['id'] if canary else '-'} weight={_cache['weight']}%", flush=True)


def pick(force: str | None = None) -> tuple[str, dict]:
    _load()
    stable = _cache["stable"] or agent.DEFAULT_RELEASE
    canary = _cache["canary"]
    if force == "canary" and canary:
        return "canary", canary
    if force == "stable" or not canary:
        return "stable", stable
    return ("canary", canary) if random.random() * 100 < _cache["weight"] else ("stable", stable)


def current() -> dict:
    _load()
    s, c = _cache["stable"] or agent.DEFAULT_RELEASE, _cache["canary"]
    return {"stable": s["id"], "canary": c["id"] if c else None, "canary_weight": _cache["weight"]}
