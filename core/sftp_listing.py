"""Presentation helpers for remote attributes (no network or Qt dependency)."""
import stat
from datetime import datetime


def describe(entry):
    size, mode, stamp = entry.st_size, entry.st_mode, entry.st_mtime
    try:
        modified = datetime.fromtimestamp(stamp).strftime('%Y-%m-%d %H:%M:%S') if stamp is not None else '—'
    except (OSError, OverflowError, ValueError):
        modified = '—'
    return [entry.filename, stat.filemode(mode) if mode is not None else '—',
            f'{size:,}' if size is not None else '—', modified]


def matches(entry, name, size_range, days, now):
    low, high = size_range
    size = entry.st_size
    return (name.casefold() in entry.filename.casefold()
            and (low is None or size is not None and size >= low)
            and (high is None or size is not None and size < high)
            and (days is None or entry.st_mtime is not None and now - days * 86400 <= entry.st_mtime <= now))
