"""Windows Task Scheduler entry for the autopilot.

Starts the nonstop loop (`autopilot --forever`) at logon and re-checks hourly, so it is restarted
within the hour if it ever stops; a second copy exits at once (lock file). Exact-time triggers were missed whenever the laptop
slept - this catches up within the hour. The task runs only while you are logged in to Windows (the
browser needs your desktop session) and may wake the laptop.
"""
from __future__ import annotations

import subprocess
import sys

from .config import PRIVATE, ROOT

TASK_NAME = "CareerAssist Autopilot"
RUNNER = PRIVATE / "run_autopilot.cmd"
LOG_DIR = PRIVATE / "logs"
CRLF = "\r\n"


def _ps(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True)


def runner_script(every_hours: float) -> str:
    log = LOG_DIR / "autopilot.log"
    return CRLF.join([
        "@echo off",
        f'cd /d "{ROOT}"',
        f'"{sys.executable}" -u -m career_assist autopilot --forever >> "{log}" 2>&1',
        "",
    ])


def install(start: str = "00:00", end: str = "23:59", every_hours: float = 6) -> str:
    if sys.platform != "win32":
        raise SystemExit("Scheduling is implemented for Windows Task Scheduler only.")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    RUNNER.write_text(runner_script(every_hours), encoding="utf-8")
    sh, sm = (int(x) for x in start.split(":"))
    eh, em = (int(x) for x in end.split(":"))
    span_min = max(60, (eh * 60 + em) - (sh * 60 + sm))
    script = (
        f"$a = New-ScheduledTaskAction -Execute '{RUNNER}';"
        f"$tr = New-ScheduledTaskTrigger -Daily -At '{start}';"
        f"$tr.Repetition = (New-ScheduledTaskTrigger -Once -At '{start}' -RepetitionInterval "
        f"(New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Minutes {span_min})).Repetition;"
        "$lg = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME;"
        "$s = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew;"
        "$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited;"
        f"Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $a -Trigger @($tr, $lg) -Settings $s "
        "-Principal $p -Force | Out-Null;"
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
            "\"next check: $($i.NextRunTime)  last check: $($i.LastRunTime)  last result: $($i.LastTaskResult)\"")
    return r.stdout.strip() if r.returncode == 0 else "not scheduled"
