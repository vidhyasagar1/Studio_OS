"""Importable handlers for process-isolation tests (must live in a real module so a spawned process can load them)."""
import os
import time
from pathlib import Path


def quick(request):
    return f"done:{request.task_id}"


def explode(request):
    raise RuntimeError("handler blew up")


def sleep_then_mark(request):
    """Sleeps, THEN writes a marker file. If the process is really killed on timeout, the marker never appears."""
    time.sleep(float(request.metadata["sleep"]))
    Path(request.metadata["marker"]).write_text(f"finished by pid {os.getpid()}")
    return "finished"
