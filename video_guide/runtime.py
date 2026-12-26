"""A disposable, loopback-only WB sandbox for recording product instructions."""

import base64
import copy
import json
import os
import secrets
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from scripts.run_wb_sim import stop_process, wait_ready

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".video-guide"
PRODUCTS = [
    ("Футболка oversize из хлопка", "молочный", 1000, 120),
    ("Футболка базовая premium", "графит", 1500, 12),
    ("Лонгслив свободного кроя", "шалфей", 1900, 84),
    ("Футболка в полоску", "полоска", 1600, 64),
    ("Топ хлопковый в рубчик", "лиловый", 1200, 160),
    ("Футболка с круглым вырезом", "песочный", 1400, 42),
]


def environment(directory):
    env = os.environ.copy()
    env.update({
        "DJANGO_SETTINGS_MODULE": "wb_simulator.settings", "DJANGO_ENV_FILE": str(ROOT / "wb_simulator/empty.env"),
        "USE_SQLITE_DATABASE": "True", "SQLITE_DATABASE_NAME": str(directory / "glado.sqlite3"),
        "USE_LOCMEM_CACHE": "True", "S3_ENABLED": "False", "SENTRY_DSN": "", "DEBUG": "True",
        "SECRET_KEY": "video-guide-isolated-test-secret-without-production-access",
        "FIELD_ENCRYPTION_KEYS": "", "FIELD_ENCRYPTION_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
        "SECURE_SSL_REDIRECT": "False", "JWT_REFRESH_COOKIE_SECURE": "False", "SESSION_COOKIE_SECURE": "False",
        "CSRF_COOKIE_SECURE": "False", "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend",
        "CELERY_BROKER_URL": "memory://", "CELERY_RESULT_BACKEND": "cache+memory://",
        "CELERY_TASK_ALWAYS_EAGER": "True", "CELERY_TASK_STORE_EAGER_RESULT": "True",
        "WB_SIMULATOR_URL": "http://127.0.0.1:8109", "WB_SIMULATOR_PUBLIC_URL": "http://127.0.0.1:8109",
        "WB_SIMULATOR_CONTROL_KEY": "video-guide-isolated-control-key-123456",
        "WB_SIMULATOR_ALLOWED_HOSTS": "localhost,127.0.0.1,::1,wb-simulator",
        "CHROME_USER_DATA_DIR": "", "WB_BROWSER_PROFILE_DIR": "", "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "ALLOWED_HOSTS": "localhost,127.0.0.1,testserver",
        "TELEGRAM_BOT_TOKEN": "", "YOOKASSA_SECRET_KEY": "", "LOG_LEVEL": "ERROR",
        "METRICS_TOKEN": "video-guide-metrics-test-only-token", "METRICS_TOKEN_FILE": "",
        "MONITORING_WB_METRICS_ENABLED": "False", "VIDEO_GUIDE_RUN_DIR": str(directory),
        "VITE_DEV_PROXY_TARGET": "http://127.0.0.1:8019",
    })
    return env


def prepare_state(path):
    from wb_simulator.server import StateStore
    store = StateStore(path)
    for seller, cabinet in store.value["cabinets"].items():
        template = copy.deepcopy(cabinet["products"][0])
        products = []
        for index, (name, color, price, stock) in enumerate(PRODUCTS):
            article = (100 if seller == "9001" else 200) + index + 1
            product = copy.deepcopy(template)
            product.update(nmID=article, imtID=article + 10000, nmUUID=f"video-{article}",
                           title=f"{name} · {color}", brand="VERA Studio", vendorCode=f"VERA-{article}",
                           description="Мягкий хлопок, продуманный крой и спокойная палитра. Базовая коллекция VERA Studio.",
                           price=price, stock=stock,
                           characteristics=[{"id": 1, "name": "Цвет", "value": [color]}, {"id": 2, "name": "Состав", "value": ["хлопок 100%"]}],
                           sizes=[{"chrtID": article * 10 + k, "techSize": size, "wbSize": size,
                                   "skus": [f"290000{article}{k}"]} for k, size in enumerate(("S", "M", "L"))])
            image = ROOT / "video_guide/assets" / f"product-{index}.png"
            if image.exists():
                asset = f"/media/guide-product-{article}.png"
                store.value.setdefault("media", {})[asset] = {"type": "image/png", "data": base64.b64encode(image.read_bytes()).decode()}
                url = "http://127.0.0.1:8109" + asset
                product["photos"] = [{"big": url, "c516x688": url, "c246x328": url}]
            products.append(product)
        cabinet["products"] = products
        cabinet["adverts"][0]["settings"]["name"] = "VERA · Поиск · Базовая коллекция"
        cabinet["adverts"][0]["nm_settings"] = [{"nm_id": p["nmID"], "bids_kopecks": {"search": 30000, "recommendations": 25000}, "subject": {"id": 69, "name": "Футболки"}} for p in products]
        for feedback in cabinet["feedbacks"]:
            feedback["text"] = "Очень приятный хлопок, аккуратные швы. Размер соответствует описанию!"
            feedback["productDetails"]["productName"] = products[0]["title"]
    store.save()


@contextmanager
def stack(directory, *, initialize=False, frontend=True):
    """All files/processes belong to this explicit .video-guide directory."""
    directory = Path(directory).resolve()
    if not directory.is_relative_to(CACHE.resolve()):
        raise ValueError("Video recording databases must stay inside backend/.video-guide")
    directory.mkdir(parents=True, exist_ok=True)
    env = environment(directory)
    processes, handles = [], []

    def launch(command, name, cwd=ROOT):
        handle = (directory / (name + ".log")).open("w", encoding="utf-8")
        handles.append(handle)
        process = subprocess.Popen(command, cwd=cwd, env=env, stdout=handle, stderr=subprocess.STDOUT)
        processes.append(process)
        return process

    try:
        if initialize:
            prepare_state(directory / "simulator.sqlite3")
        sim = launch([sys.executable, "-m", "wb_simulator.server", "--port", "8109", "--state", str(directory / "simulator.sqlite3")], "simulator")
        wait_ready("http://127.0.0.1:8109/health/", sim)
        if initialize:
            for arguments in (["manage.py", "migrate", "--noinput", "--verbosity", "0"], ["manage.py", "seed_wb_sim"], ["-m", "video_guide.seed"]):
                subprocess.run([sys.executable, *arguments], cwd=ROOT, env=env, check=True)
        web = launch([sys.executable, "manage.py", "runserver", "127.0.0.1:8019", "--noreload"], "backend")
        wait_ready("http://127.0.0.1:8019/health/", web)
        if frontend:
            ui_root = ROOT.parent / "glado-frontend"
            node = shutil.which("node") or str(ROOT.parent / ".audit-tools/node.exe")
            ui = launch([node, "node_modules/vite/bin/vite.js", "--host", "127.0.0.1", "--port", "4184", "--strictPort"], "frontend", ui_root)
            wait_ready("http://127.0.0.1:4184", ui)
        yield {"frontend": "http://127.0.0.1:4184", "backend": "http://127.0.0.1:8019", "environment": env}
    finally:
        for process in reversed(processes):
            stop_process(process)
        for handle in handles:
            handle.close()
