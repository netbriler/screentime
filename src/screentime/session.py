"""Whether this account's session is in front of someone, so this Mac's usage nobody was looking at can be marked.

Screen Time keeps counting the app that was in front as used while nobody can see it: with fast user switching in the
account left behind, and while the lid is closed or the screen locked but the Mac stays awake (a build running, a
chat with an agent). A third launchd agent runs ``python -m screentime.session`` every ``launchd.CONSOLE_INTERVAL_S``
seconds in this session, on screen or not. The session counts as away when another account owns ``/dev/console``,
or when this one owns it but the screen is locked or the display asleep (a closed lid without an external display puts
it to sleep). Real sleep runs nothing, so each run also reads the kernel's last sleep and wake times and keeps that
stretch too. Each stretch is kept in ``away.json`` as ``[start, end]`` (``end`` null while it lasts); only this agent
writes the file, the tracker only reads it. Events are only marked, never cut.

It imports nothing but this module and the config's paths, so a run costs a Python start, one ``stat`` and a
CoreGraphics call.
"""

from __future__ import annotations

import ctypes
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import struct
import tempfile

from .config import data_dir

CONSOLE = "/dev/console"
KEEP = timedelta(days=35)  # longer than macOS keeps history, so a resend marks old events the same way
# Less time than this with another account on screen does not mark an event: a sample is seconds apart, and an app
# left in front during a switch is either a glance or the whole time away.
MIN_OVERLAP = timedelta(seconds=60)

Away = list[list[str | None]]


def away_path() -> Path:
    return data_dir() / "away.json"


def on_console() -> bool | None:
    """True when this account owns the console (another account is not on screen), None when it cannot be told."""
    try:
        return os.stat(CONSOLE).st_uid == os.getuid()
    except OSError:
        return None


def _screen_in_use() -> bool | None:
    """False when this session's screen is locked or its display asleep, None when it cannot be told."""
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        cg.CGDisplayIsAsleep.argtypes = [ctypes.c_uint32]
        cg.CGDisplayIsAsleep.restype = ctypes.c_bool
        if cg.CGDisplayIsAsleep(cg.CGMainDisplayID()):
            return False
        cg.CGSessionCopyCurrentDictionary.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFBooleanGetValue.restype = ctypes.c_bool
        cf.CFBooleanGetValue.argtypes = [ctypes.c_void_p]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        info = cg.CGSessionCopyCurrentDictionary()
        if not info:
            return None
        try:
            key = cf.CFStringCreateWithCString(None, b"CGSSessionScreenIsLocked", 0x08000100)  # UTF-8
            locked = cf.CFDictionaryGetValue(info, key)  # only there while locked
            cf.CFRelease(key)
            return not (locked and cf.CFBooleanGetValue(locked))
        finally:
            cf.CFRelease(info)
    except (OSError, AttributeError):
        return None


def on_screen() -> bool | None:
    """True when this account is on screen and someone can see it, None when it cannot be told."""
    console = on_console()
    if not console:
        return console
    return _screen_in_use() is not False


def _kernel_time(name: bytes) -> datetime | None:
    try:
        libc = ctypes.CDLL(None)
        buf = ctypes.create_string_buffer(16)
        size = ctypes.c_size_t(16)
        if libc.sysctlbyname(name, buf, ctypes.byref(size), None, 0) != 0 or size.value < 12:
            return None
        sec, usec = struct.unpack_from("qi", buf.raw)
    except (OSError, AttributeError, struct.error):
        return None
    return datetime.fromtimestamp(sec + usec / 1e6, UTC) if sec > 0 else None


def last_sleep() -> tuple[datetime, datetime] | None:
    """The Mac's last sleep as ``(went to sleep, woke)``, None while there is none or it cannot be told."""
    slept, woke = _kernel_time(b"kern.sleeptime"), _kernel_time(b"kern.waketime")
    return (slept, woke) if slept and woke and woke > slept else None


def add_closed(away: Away, start: datetime, end: datetime) -> bool:
    """Keep a finished stretch, merged with those it overlaps; True when it changed ``away``."""
    is_open = bool(away) and away[-1][1] is None
    if is_open and end >= datetime.fromisoformat(away[-1][0]):
        # It reaches the stretch still open: that one starts at the earlier of the two instead.
        if start >= datetime.fromisoformat(away[-1][0]):
            return False
        away[-1][0] = start.isoformat()
        return True
    closed = [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in (away[:-1] if is_open else away)]
    if any(a <= start and end <= b for a, b in closed):
        return False
    merged: list[tuple[datetime, datetime]] = []
    for a, b in sorted([*closed, (start, end)]):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    away[:] = [[a.isoformat(), b.isoformat()] for a, b in merged] + ([away[-1]] if is_open else [])
    return True


def load(path: Path | None = None) -> Away:
    try:
        data = json.loads((path or away_path()).read_text("utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _save(away: Away, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".away-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(away, handle)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def record(away: Away, now: datetime, on: bool | None) -> bool:
    """Open or close a stretch in ``away`` from one sample; True when it changed."""
    is_open = bool(away) and away[-1][1] is None
    before = len(away)
    changed = False
    if on is False and not is_open:
        away.append([now.isoformat(), None])
        changed = True
    elif on is True and is_open:
        away[-1][1] = now.isoformat()
        changed = True
    horizon = (now - KEEP).isoformat()
    away[:] = [stretch for stretch in away if stretch[1] is None or stretch[1] >= horizon]
    return changed or len(away) != before


def sample(path: Path | None = None, now: datetime | None = None) -> bool | None:
    """Take one sample and write ``away.json`` when it changes anything."""
    path = path or away_path()
    away = load(path)
    on = on_screen()
    sleep = last_sleep()
    now = now or datetime.now(UTC)
    changed = add_closed(away, *sleep) if sleep and sleep[1] >= now - KEEP else False
    if record(away, now, on) or changed:
        _save(away, path)
    return on


def in_background(start: datetime, end: datetime, away: Away, now: datetime) -> bool:
    """Whether a stretch from ``start`` to ``end`` was at least a minute while nobody could see this session."""
    overlap = timedelta()
    for away_start, away_end in away:
        stretch_start = datetime.fromisoformat(away_start)
        stretch_end = datetime.fromisoformat(away_end) if away_end else now
        overlap += max(timedelta(), min(end, stretch_end) - max(start, stretch_start))
    return overlap >= MIN_OVERLAP


if __name__ == "__main__":
    sample()
