"""Daily Windows Task Scheduler entry for the autopilot.

The task runs only while you are logged in to Windows (the browser needs your desktop session),
wakes the laptop if it is asleep, and catches up after a missed run.
"""
from __future__ import annotations

import subprocess
import sys

from .config import PRIVATE, ROOT

TASK_NAME = "CareerAssist Autopilot"
RUNNER = PRIVATE / "run_autopilot.cmd"
LOG_DIR = PRIVATE / "logs"


def _ps(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True)


def install(times: list[str]) -> str:
    if sys.platform != "win32":
        raise SystemExit("Scheduling is implemented for Windows Task Scheduler only.")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    RUNNER.write_text(
        "@echo off\r\n"
        f'cd /d "{ROOT}"\r\n'
        f'"{sys.executable}" -u -m career_assist autopilot >> "{LOG_DIR / "autopilot.log"}" 2>&1\r\n',
        encoding="utf-8")
    triggers = ", ".join(f"(New-ScheduledTaskTrigger -Daily -At '{t}')" for t in times)
    script = (
        f"$a = New-ScheduledTaskAction -Execute '{RUNNER}';"
        f"$t = @({triggers});"
        "$s = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 3) -MultipleInstances IgnoreNew;"
        "$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited;"
        f"Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $a -Trigger $t -Settings $s -Principal $p -Force | Out-Null;"
        f"(Get-ScheduledTask -TaskName '{TASK_NAME}' | Get-ScheduledTaskInfo).NextRunTime"
    )
    r = _ps(script)
    if r.returncode != 0:
        raise SystemExit(f"Could not create the scheduled task:\n{r.stderr.strip()}")
    return r.stdout.strip()


def remove() -> None:
    r = _ps(f"Unregister-ScheduledTask -TaskName '{TASK_NAME}' -Confirm:$false")
    if r.returncode != 0:
        raise SystemExit(f"Could not remove the task:\n{r.stderr.strip()}")


def status() -> str:
    r = _ps(f"$i = Get-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction Stop | Get-ScheduledTaskInfo;"
            "\"next run: $($i.NextRunTime)  last run: $($i.LastRunTime)  last result: $($i.LastTaskResult)\"")
    return r.stdout.strip() if r.returncode == 0 else "not scheduled"
