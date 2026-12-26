"""Refresh public product previews from the same isolated demo as the welcome film."""

import argparse
import hashlib
import json
from contextlib import nullcontext
from datetime import date, timedelta

from PIL import Image
from playwright.sync_api import sync_playwright

from video_guide.capture import CHROME, login
from video_guide.runtime import CACHE, ROOT, stack


SCENES = {
    "overview": "/",
    "profit": "/unit-economics?cabinet=1&article=101",
    "advertising": "/autobidder?cabinet=1&article=101",
    "supply": "/leftovers?cabinet=1",
}


def prepare_scene(page, name):
    if name == "profit":
        page.get_by_role("button", name="Рассчитать", exact=True).click()
        page.locator(".unit-kpi-grid").wait_for()
        page.locator(".unit-kpi-grid").evaluate("el => el.scrollIntoView({block:'center',behavior:'instant'})")
    elif name == "advertising":
        page.locator(".autobidder-main-filters").scroll_into_view_if_needed()
    elif name == "supply":
        page.locator("summary").filter(has_text="План закупки с бюджетом и сроками поставки").first.click()
        page.get_by_label("Дата оплаты новой закупки", exact=True).fill((date.today() + timedelta(days=1)).isoformat())
        for label, value in [
            ("Артикул закупки", "101"),
            ("Доступный остаток, шт.", "120"),
            ("Ожидаемый спрос, шт./день", "12"),
            ("Закупочная цена, ₽", "250"),
        ]:
            page.get_by_label(label, exact=True).fill(value)
        page.get_by_role("button", name="Добавить товар в план", exact=True).click()
        page.get_by_label("Бюджет закупки, ₽ (пусто — без ограничения)", exact=True).fill("120000")
        cash = page.locator("summary").filter(has_text="Деньги и даты поступлений").first
        cash.click()
        page.get_by_label("Доступные деньги на сегодня, ₽", exact=True).fill("120000")
        cash.click()
        page.get_by_role("button", name="Рассчитать закупку", exact=True).click()
        download = page.get_by_role("button", name="Скачать план CSV", exact=True)
        download.wait_for()
        download.evaluate("el => el.scrollIntoView({block:'end',behavior:'instant'})")


def capture(names):
    references = CACHE / "landing-references"
    references.mkdir(parents=True, exist_ok=True)
    destination = ROOT.parent / "glado-frontend/public/landing"
    destination.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROME, headless=True)
        try:
            context = browser.new_context(viewport={"width": 1600, "height": 960}, locale="ru-RU")
            context.add_init_script("localStorage.setItem('glado.theme','light')")
            page = context.new_page()
            login(page)
            for name in names:
                page.goto("http://127.0.0.1:4184" + SCENES[name])
                page.locator("h1").first.wait_for()
                page.locator(".operation-progress").first.wait_for(state="hidden")
                page.wait_for_timeout(1200)
                prepare_scene(page, name)
                page.wait_for_timeout(800)
                original = references / f"{name}.png"
                page.screenshot(path=str(original))
                target = destination / f"{name}-preview.webp"
                with Image.open(original) as screenshot:
                    screenshot.convert("RGB").save(target, quality=88, method=6)
                metadata = {
                    "route": SCENES[name], "viewport": [1600, 960], "demo_only": True,
                    "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                    "recipe_sha256": hashlib.sha256((ROOT / "video_guide/landing.py").read_bytes()).hexdigest(),
                }
                (references / f"{name}.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
                print(f"Updated {target.name}", flush=True)
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=list(SCENES), help="Refresh only one preview")
    parser.add_argument("--external-server", action="store_true", help="Reuse an already running video demo sandbox")
    args = parser.parse_args()
    sandbox = CACHE / "landing-runtime" / date.today().isoformat()
    runtime = nullcontext() if args.external_server else stack(sandbox, initialize=not (sandbox / "context.json").exists())
    with runtime:
        capture([args.only] if args.only else list(SCENES))


if __name__ == "__main__":
    main()
