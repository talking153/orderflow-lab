# Reduced copy of orb-sip orb/config.py (working tree, 2026-10-19), sha256 317d3df35997.
# Only the pieces that alpaca_client, costs, calendar_nyse and metrics import (PROJECT_ROOT,
# RATE_PER_MIN) plus ET, to_date and the two atomic-write helpers; function bodies are unchanged.
"""Shared constants and small helpers for orderflow-lab (reduced copy of orb-sip's config)."""
import os
import threading
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent

ET = ZoneInfo("America/New_York")

RATE_PER_MIN = 180              # global request ceiling (Basic plan allows 200/min)


def to_date(x):
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    return date.fromisoformat(str(x))


def atomic_write_text(path, text):
    """Write `text` to `path` through a temp file in the same directory, then rename."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-%d" % os.getpid())
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def atomic_write_parquet(df, path):
    """Write a DataFrame to `path` atomically (temp file in the same directory, then rename).

    On any failure (including BaseException) the temp file is removed and `path` is untouched.
    Returns the number of bytes written.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-%d-%d" % (os.getpid(), threading.get_ident()))
    try:
        df.to_parquet(tmp, index=False)
        size = tmp.stat().st_size
        os.replace(tmp, path)
        return size
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
