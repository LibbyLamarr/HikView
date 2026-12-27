"""
Unattended TV mode: a small supervisor that keeps the viewer running for days.

The supervisor starts the viewer as a child process and restarts it if it crashes, if its window stops
responding, or when the viewer asks for its nightly restart. Closing the viewer normally ends both.
"""

import json
import logging
import subprocess
import sys
import time
from pathlib import Path

from .paths import get_config_dir

CHILD_FLAG = "--tv-child"
RESTART_EXIT_CODE = 75
HEARTBEAT_SECONDS = 10
STALE_AFTER_SECONDS = 90
AUTOSTART_NAME = "HikView TV"


def heartbeat_path() -> Path:
    return get_config_dir() / "tv_heartbeat"


def beat():
    try:
        heartbeat_path().write_text(str(int(time.time())), encoding="ascii")
    except OSError:
        pass


def is_enabled() -> bool:
    """Read the setting directly, so the supervisor does not need to load the whole application."""
    for name in ("config.json", "config.json.bak"):
        try:
            return bool(json.loads((get_config_dir() / name).read_text(encoding="utf-8")).get("tv_mode"))
        except (OSError, ValueError, AttributeError):
            continue
    return False


def acquire_single_instance():
    """Return a lock object, or None if a supervisor already runs. The lock ends with the process."""
    lock = open(get_config_dir() / "tv_mode.lock", "a+", encoding="ascii")
    try:
        if sys.platform == "win32":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lock
    except OSError:
        lock.close()
        return None


def log_to_file():
    """The supervisor has its own small log, because two processes cannot rotate the same file."""
    path = get_config_dir() / "tv_supervisor.log"
    if path.exists() and path.stat().st_size > 1_000_000:
        path.unlink()
    logging.basicConfig(filename=path, level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


def _program() -> list:
    """Command line that starts this application without a console window."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    windowed = Path(sys.executable).with_name("pythonw.exe")
    main_script = Path(__file__).resolve().parent.parent / "main.py"
    return [str(windowed if windowed.exists() else sys.executable), str(main_script)]


def supervise(command=None, stale_after: float = STALE_AFTER_SECONDS, poll: float = 1.0) -> int:
    """Run the viewer until it is closed normally. Returns the process exit code."""
    command = command or _program() + [CHILD_FLAG]
    failures = 0
    while True:
        beat()
        started = time.monotonic()
        last_beat, last_change = None, started
        child = subprocess.Popen(command)
        code = None
        while code is None:
            time.sleep(poll)
            code = child.poll()
            # Compare file changes against the monotonic clock, so clock corrections cannot trigger a restart
            try:
                current = heartbeat_path().stat().st_mtime_ns
            except OSError:
                current = last_beat
            now = time.monotonic()
            if current != last_beat or now - last_change > stale_after * 3:
                # A very long gap means the PC was asleep, not that the viewer is stuck
                last_beat, last_change = current, now
            elif code is None and now - last_change > stale_after:
                logging.error("TV mode: the viewer stopped responding, restarting it")
                child.kill()
                child.wait()
                code = -1
        if code == 0:
            return 0
        if code == RESTART_EXIT_CODE:
            failures = 0
            continue
        failures = 1 if time.monotonic() - started > 600 else failures + 1
        delay = min(60, 2 ** min(failures, 6))
        logging.error("TV mode: the viewer exited with code %s, restarting in %d s", code, delay)
        time.sleep(delay)


def keep_display_on(enabled: bool):
    """Stop Windows from sleeping or turning the screen off while the viewer runs."""
    if sys.platform != "win32":
        return
    import ctypes

    ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x1, 0x2
    flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED if enabled else 0)
    ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))


def set_autostart(enabled: bool):
    """Start the viewer when the current Windows user signs in."""
    if sys.platform != "win32":
        return
    import winreg

    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
        if enabled:
            winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(_program()))
        else:
            try:
                winreg.DeleteValue(key, AUTOSTART_NAME)
            except FileNotFoundError:
                pass
