"""One-command isolated stack: python scripts/run_wb_sim.py --test (or --serve)."""

import argparse
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
from contextlib import closing
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent


def wait_ready(url, process, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Service stopped before becoming ready: {url}")
        try:
            with urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"Service readiness timed out: {url}")


def stop_process(process):
    import psutil
    if process.poll() is not None:
        return
    try:
        parent = psutil.Process(process.pid)
        children = parent.children(recursive=True)
    except psutil.NoSuchProcess:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
    # These are children of the subprocess we created, never unrelated services.
    for child in children:
        try:
            child.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(children, timeout=3)
    for child in alive:
        try:
            child.kill()
        except psutil.NoSuchProcess:
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--test", action="store_true")
    group.add_argument("--serve", action="store_true")
    parser.add_argument("--scale", action="store_true", help="Serve 1500 products and 365 days in a separate sandbox")
    parser.add_argument("--frontend", type=Path, default=ROOT.parent / "glado-frontend")
    parser.add_argument("--node", default=shutil.which("node") or str(ROOT.parent / ".audit-tools/node.exe"))
    parser.add_argument("--backend-port", type=int, default=8009)
    parser.add_argument("--frontend-port", type=int, default=4183)
    parser.add_argument("--sim-port", type=int, default=8099)
    parser.add_argument("--database-template", type=Path, help="Copy a previous isolated DB for faster repeat runs; source remains unchanged")
    parser.add_argument("--run-id", help="Named isolated preview directory; never a production environment")
    args = parser.parse_args()
    if args.scale:
        if not args.serve or args.database_template or args.run_id:
            parser.error("--scale requires --serve and its dedicated database")
        args.run_id = "scale-1500"
    frontend = args.frontend.resolve()
    if not Path(args.node).is_file() or not (frontend / "node_modules/vite/bin/vite.js").is_file():
        parser.error("Install frontend dependencies and provide --node PATH if Node is not on PATH")
    for port in (args.backend_port, args.frontend_port, args.sim_port):
        with socket.socket() as check:
            try:
                check.bind(("127.0.0.1", port))
            except OSError:
                parser.error(f"Port {port} is already in use. Choose another port.")
    if args.run_id and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", args.run_id):
        parser.error("run-id must be a short lowercase sandbox identifier")
    name = args.run_id or (datetime.now().strftime("run-%Y%m%d-%H%M%S-%f") if args.test else "development")
    run_dir = ROOT / ".wb-sim" / name
    run_dir.mkdir(parents=True, exist_ok=True)
    if args.database_template:
        template = args.database_template.resolve()
        if not template.is_relative_to((ROOT / ".wb-sim").resolve()) or not template.is_file():
            parser.error("Database templates must be existing files inside the backend .wb-sim directory")
        with closing(sqlite3.connect(template.as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(run_dir / "glado.sqlite3")) as destination:
                source.backup(destination)
    key = os.environ.get("WB_SIMULATOR_CONTROL_KEY") or secrets.token_urlsafe(24)
    if len(key) < 16:
        parser.error("WB_SIMULATOR_CONTROL_KEY must contain at least 16 characters")
    (run_dir / "control-key.txt").write_text(key, encoding="utf-8")
    sim_url = f"http://127.0.0.1:{args.sim_port}"
    backend_url = f"http://127.0.0.1:{args.backend_port}"
    frontend_url = f"http://127.0.0.1:{args.frontend_port}"
    environment = os.environ.copy()
    # Force isolation even when the calling shell contains production settings.
    environment.update({"DJANGO_SETTINGS_MODULE": "wb_simulator.settings", "DJANGO_ENV_FILE": str(ROOT / "wb_simulator/empty.env"),
        "USE_SQLITE_DATABASE": "True", "SQLITE_DATABASE_NAME": str(run_dir / "glado.sqlite3"),
        "USE_LOCMEM_CACHE": "True", "S3_ENABLED": "False", "SENTRY_DSN": "", "DEBUG": "True",
        "SECRET_KEY": "glado-wb-simulator-isolated-testing-secret", "FIELD_ENCRYPTION_KEYS": "",
        "FIELD_ENCRYPTION_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
        "SECURE_SSL_REDIRECT": "False", "JWT_REFRESH_COOKIE_SECURE": "False", "SESSION_COOKIE_SECURE": "False",
        "CSRF_COOKIE_SECURE": "False", "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend",
        "CELERY_BROKER_URL": "memory://", "CELERY_RESULT_BACKEND": "cache+memory://",
        "CELERY_TASK_ALWAYS_EAGER": "True", "CELERY_TASK_STORE_EAGER_RESULT": "True",
        "WB_SIMULATOR_URL": sim_url, "WB_SIMULATOR_PUBLIC_URL": sim_url, "WB_SIMULATOR_CONTROL_KEY": key,
        "WB_SIMULATOR_ALLOWED_HOSTS": "localhost,127.0.0.1,::1,wb-simulator",
        "CHROME_USER_DATA_DIR": "", "WB_BROWSER_PROFILE_DIR": "",
        "VITE_DEV_PROXY_TARGET": backend_url, "PLAYWRIGHT_BASE_URL": frontend_url,
        "PLAYWRIGHT_EXTERNAL_SERVER": "1", "WB_SIM_E2E": "1", "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
        "WB_SIM_REPORT_DIR": str(run_dir / "browser"), "ALLOWED_HOSTS": "localhost,127.0.0.1",
        "TELEGRAM_BOT_TOKEN": "", "YOOKASSA_SECRET_KEY": "", "LOG_LEVEL": "ERROR"})
    environment["WB_SIM_SCALE"] = "1" if args.scale else "0"
    if args.scale:
        environment["JWT_REFRESH_COOKIE_NAME"] = "glado_scale_refresh"
        environment["JWT_ACCOUNT_COOKIE_PREFIX"] = "glado_scale_account_"
    environment["PATH"] = str(Path(args.node).resolve().parent) + os.pathsep + environment.get("PATH", "")
    processes, logs = [], []

    def run(command, cwd=ROOT):
        subprocess.run(command, cwd=cwd, env=environment, check=True)

    def launch(command, filename, cwd=ROOT):
        log = (run_dir / filename).open("w", encoding="utf-8")
        logs.append(log)
        process = subprocess.Popen(command, cwd=cwd, env=environment, stdout=log, stderr=subprocess.STDOUT)
        processes.append(process)
        return process

    try:
        simulator = launch([sys.executable, "-m", "wb_simulator.server", "--port", str(args.sim_port),
                            "--state", str(run_dir / "simulator.sqlite3")], "simulator.log")
        wait_ready(sim_url + "/health/", simulator)
        run([sys.executable, "manage.py", "migrate", "--noinput", "--verbosity", "0"])
        run([sys.executable, "manage.py", "seed_wb_sim"])
        web = launch([sys.executable, "manage.py", "runserver", f"127.0.0.1:{args.backend_port}", "--noreload"], "backend.log")
        wait_ready(backend_url + "/health/", web)
        ui = launch([args.node, "node_modules/vite/bin/vite.js", "--host", "127.0.0.1", "--port", str(args.frontend_port), "--strictPort"],
                    "frontend.log", frontend)
        wait_ready(frontend_url, ui)
        print(f"Frontend: {frontend_url}\nWB simulator: {sim_url}\nArtifacts: {run_dir}", flush=True)
        (run_dir / "run.json").write_text(json.dumps({"frontend": frontend_url, "backend": backend_url,
            "simulator": sim_url, "mode": "local-sqlite-celery-eager", "created": datetime.now().isoformat()}), encoding="utf-8")
        if args.test:
            run([sys.executable, "manage.py", "verify_wb_sim"])
            run([args.node, "node_modules/@playwright/test/cli.js", "test", "--config", "playwright.wb-sim.config.js"], frontend)
            print("WB SIMULATOR E2E: PASSED", flush=True)
        else:
            print("Login: wb-sim / Glado-Simulator-123!\nCtrl+C stops only this stack.", flush=True)
            while True:
                if any(p.poll() is not None for p in processes):
                    raise RuntimeError("A sandbox service stopped; inspect the log directory")
                time.sleep(1)
    finally:
        try:
            request = Request(sim_url + "/__control/journal", headers={"X-Simulator-Key": key})
            with urlopen(request, timeout=3) as response:
                journal = json.load(response)
            (run_dir / "wb-request-journal.json").write_text(json.dumps(journal, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        for process in reversed(processes):
            stop_process(process)
        for log in logs:
            log.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
