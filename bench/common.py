"""Shared helpers: key loading, percentiles, result files."""
import json
import math
import os
import time
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent


def load_env():
    """Non-empty values in .env win over (possibly stale) system variables."""
    for key, value in dotenv_values(ROOT / ".env").items():
        if value:
            os.environ[key] = value.strip()


def percentile(values, q):
    """Nearest-rank percentile, so every reported number was really observed."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)] if ordered else None


def ms(value):
    return "-" if value is None else f"{value:.0f}"


def save(name, payload):
    folder = ROOT / "bench" / "results"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path
