"""Local operations: start, stop and inspect the dashboard process from the command line (Windows).

Safety properties (tested by really starting and stopping a dashboard on a loopback port):
  * The dashboard is started with `--server.address 127.0.0.1`: it never listens on the network.
  * The process is recorded in `<data dir>/run/dashboard.json` with its pid AND its creation time. `stop` only ever terminates a process
    whose pid and creation time both match the record, so a stale file or a reused pid can never make it kill something else.
  * `start` refuses when the recorded process is alive, or when the port is already taken by another program.
  * No shell is used anywhere; arguments are passed as lists; the only external program run is `taskkill` with a numeric pid.
  * Nothing here needs a sign-in because it only controls a local process (the same as running scripts\\run_dashboard.bat); every action
    inside the dashboard is still authorized by the application."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from ..core.config import PROJECT_ROOT
from ..core.exceptions import ConfigurationError, ConflictError, StudioOSError

APP = PROJECT_ROOT / "src" / "studioos" / "dashboard" / "app.py"
DEFAULT_PORT = 8501
_STILL_ACTIVE = 259


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    ft = ctypes.POINTER(wintypes.FILETIME)
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.GetProcessTimes.argtypes = [wintypes.HANDLE, ft, ft, ft, ft]
    k.GetProcessTimes.restype = wintypes.BOOL
    k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.GetExitCodeProcess.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    return ctypes, wintypes, k


def process_identity(pid: int) -> Optional[int]:
    """Creation time (Windows FILETIME) of a LIVE process, or None if there is no such running process. (pid, creation time) is unique
    for the lifetime of the machine session, unlike the pid alone."""
    if sys.platform != "win32" or not isinstance(pid, int) or pid <= 0:
        return None
    ctypes, wintypes, k = _kernel32()
    handle = k.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        code = wintypes.DWORD()
        if not k.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != _STILL_ACTIVE:
            return None
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not k.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return (created.dwHighDateTime << 32) | created.dwLowDateTime
    finally:
        k.CloseHandle(handle)


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1.0)
        return s.connect_ex((host, port)) == 0


def healthy(port: int, timeout: float = 2.0) -> bool:
    """True when a Streamlit server answers its health endpoint on the loopback interface (never any other host)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/_stcore/health", timeout=timeout) as r:   # nosec: fixed loopback URL
            return r.read().strip() == b"ok"
    except (urllib.error.URLError, OSError, ValueError):
        return False


class DashboardProcess:
    def __init__(self, settings, port: int = DEFAULT_PORT, python: Optional[str] = None):
        if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
            raise ConfigurationError("the port must be a whole number between 1024 and 65535")
        self.settings, self.port = settings, port
        self.python = python or sys.executable
        self.state_file = Path(settings.db_path).parent / "run" / "dashboard.json"

    # ------------------------------------------------------------------ state
    def _read(self) -> Optional[dict[str, Any]]:
        try:
            d = json.loads(self.state_file.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) and isinstance(d.get("pid"), int) and isinstance(d.get("identity"), int) else None
        except (OSError, ValueError):
            return None

    def _write(self, data: dict[str, Any]) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def _recorded_alive(self) -> Optional[dict[str, Any]]:
        rec = self._read()
        if rec is not None and process_identity(rec["pid"]) == rec["identity"]:
            return rec
        return None

    def status(self) -> dict[str, Any]:
        rec = self._recorded_alive()
        if rec is None:
            stale = self.state_file.exists()
            return {"running": False, "stale_record": stale, "port": self.port, "port_in_use_by_someone": port_in_use(self.port)}
        return {"running": True, "pid": rec["pid"], "port": rec["port"], "healthy": healthy(rec["port"]),
                "started_at": rec["started_at"], "url": f"http://localhost:{rec['port']}", "log": rec["log"]}

    # ------------------------------------------------------------------ start / stop
    def start(self, wait: float = 90.0) -> dict[str, Any]:
        if sys.platform != "win32":
            raise ConfigurationError("process control is implemented for Windows only")
        alive = self._recorded_alive()
        if alive is not None:
            raise ConflictError(f"the dashboard is already running (pid {alive['pid']}, port {alive['port']}); stop it first")
        if port_in_use(self.port):
            raise ConfigurationError(f"port {self.port} is already used by another program; choose another with --port")
        if not APP.is_file():
            raise ConfigurationError(f"dashboard application not found: {APP}")
        log_dir = Path(self.settings.log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        log = log_dir / "dashboard.out.log"
        env = dict(os.environ)
        env["PYTHONPATH"] = str(PROJECT_ROOT / "src") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        argv = [self.python, "-m", "streamlit", "run", str(APP), "--server.address", "127.0.0.1", "--server.port", str(self.port),
                "--server.headless", "true", "--browser.gatherUsageStats", "false"]
        flags = 0x00000008 | 0x00000200 | 0x08000000      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        with open(log, "ab") as sink:
            proc = subprocess.Popen(argv, shell=False, cwd=str(PROJECT_ROOT), env=env, stdin=subprocess.DEVNULL, stdout=sink,
                                    stderr=subprocess.STDOUT, creationflags=flags, close_fds=True)
        identity = process_identity(proc.pid)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise StudioOSError(f"the dashboard exited during start-up (code {proc.returncode}); see {log}")
            if healthy(self.port):
                break
            time.sleep(0.5)
        else:
            self._terminate(proc.pid, identity, grace=3)
            raise StudioOSError(f"the dashboard did not answer on port {self.port} within {wait:g}s; it was stopped; see {log}")
        rec = {"pid": proc.pid, "identity": identity, "port": self.port, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "log": str(log)}
        self._write(rec)
        return {"started": True, "pid": proc.pid, "url": f"http://localhost:{self.port}", "log": str(log)}

    @staticmethod
    def _terminate(pid: int, identity: Optional[int], grace: float) -> bool:
        """Stop the process tree of `pid` only if (pid, identity) still match. Polite first, forced after `grace` seconds."""
        if identity is None or process_identity(pid) != identity:
            return False
        for force in (False, True):
            argv = ["taskkill", "/PID", str(int(pid)), "/T"] + (["/F"] if force else [])
            subprocess.run(argv, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            end = time.monotonic() + (grace if not force else 10)
            while time.monotonic() < end:
                if process_identity(pid) != identity:
                    return True
                time.sleep(0.25)
        return process_identity(pid) != identity

    def stop(self, grace: float = 8.0) -> dict[str, Any]:
        rec = self._read()
        if rec is None:
            return {"stopped": False, "reason": "no dashboard is recorded as running"}
        if process_identity(rec["pid"]) != rec["identity"]:
            self.state_file.unlink(missing_ok=True)
            return {"stopped": False, "reason": "the recorded process is no longer running (the stale record was removed); nothing was killed"}
        ok = self._terminate(rec["pid"], rec["identity"], grace)
        if ok:
            self.state_file.unlink(missing_ok=True)
            return {"stopped": True, "pid": rec["pid"]}
        raise StudioOSError(f"could not stop process {rec['pid']}; it is still running (record kept)")
