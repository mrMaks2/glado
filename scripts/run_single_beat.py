"""One scheduler per shared volume. The kernel lock survives no dead process."""
import fcntl
import os
import signal
import subprocess
import sys
from pathlib import Path

lock_path = Path(os.getenv("BEAT_LOCK_PATH", "/beat/scheduler.lock"))
lock_path.parent.mkdir(parents=True, exist_ok=True)
with lock_path.open("a") as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("Another beat owns the shared scheduler lock")
    child = subprocess.Popen(["celery", "-A", "glado_project", "beat", "-l", "info", "--schedule", str(lock_path.with_name("schedule"))])
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda sig, frame: child.send_signal(sig))
    sys.exit(child.wait())
