"""Nonstop mode: run the autopilot back to back for as long as the laptop is on and charging.

Each cycle is a separate `autopilot` process (with its own watchdog), so a hung or crashed run never stops
the loop. Searches rotate by themselves - every run takes the least-recently-searched title/city queries per
site - so consecutive cycles cover different filters and sites. On battery the loop just waits.
Only one copy runs at a time (lock file holding the PID).
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime

from .config import PRIVATE, ROOT

LOCK = PRIVATE / "autopilot_forever.lock"


def on_ac_power() -> bool:
    if sys.platform != "win32":
        return True
    import ctypes

    class _Status(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_byte), ("BatteryFlag", ctypes.c_byte),
                    ("BatteryLifePercent", ctypes.c_byte), ("SystemStatusFlag", ctypes.c_byte),
                    ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
    s = _Status()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
        return True
    return s.ACLineStatus != 0            # 1 = plugged in, 255 = unknown (desktop): treat as plugged in


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def acquire_lock() -> bool:
    if LOCK.exists():
        try:
            pid = int(LOCK.read_text().strip() or 0)
        except ValueError:
            pid = 0
        if pid and pid != os.getpid() and _pid_alive(pid):
            return False
    LOCK.write_text(str(os.getpid()))
    return True


def ensure_dashboard(port: int = 8501) -> None:
    """Keep the review dashboard up (http://localhost:8501) while the loop runs."""
    import socket
    with socket.socket() as s:
        s.settimeout(1)
        if s.connect_ex(("127.0.0.1", port)) == 0:
            return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen([sys.executable, "-m", "career_assist", "dashboard", "--no-browser"], cwd=str(ROOT),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)


def _wait(minutes: float) -> None:
    """Sleep by the wall clock in short steps, so a laptop sleep/resume never leaves the loop stuck."""
    end = time.time() + minutes * 60
    while time.time() < end:
        time.sleep(min(30, max(1, end - time.time())))


def run_forever(pause_minutes: float = 5, battery_check_minutes: float = 5, log=print) -> None:
    if not acquire_lock():
        log(f"{datetime.now():%Y-%m-%d %H:%M} nonstop mode already running - nothing to do")
        return
    log(f"{datetime.now():%Y-%m-%d %H:%M} nonstop mode started (pid {os.getpid()})")
    waiting = False
    try:
        while True:
            if not on_ac_power():
                if not waiting:
                    log(f"{datetime.now():%Y-%m-%d %H:%M} on battery - paused until the charger is plugged in")
                    waiting = True
                _wait(battery_check_minutes)
                continue
            if waiting:
                log(f"{datetime.now():%Y-%m-%d %H:%M} charger plugged in - resuming")
            waiting = False
            try:
                ensure_dashboard()
            except Exception:
                pass
            started = time.time()
            code = subprocess.call([sys.executable, "-u", "-m", "career_assist", "autopilot"], cwd=str(ROOT))
            took = (time.time() - started) / 60
            log(f"{datetime.now():%Y-%m-%d %H:%M} cycle finished in {took:.0f} min (exit {code}); "
                f"next in {pause_minutes:g} min")
            _wait(pause_minutes)
    finally:
        try:
            if LOCK.exists() and LOCK.read_text().strip() == str(os.getpid()):
                LOCK.unlink()
        except OSError:
            pass
