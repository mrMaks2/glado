"""Read visible controls from the real sandbox to author robust capture recipes."""

import json
from pathlib import Path
from playwright.sync_api import sync_playwright
from video_guide.runtime import CACHE

ROUTES = ["/", "/tokens", "/statistics", "/rabochka", "/products/101", "/unit-economics", "/repricer", "/autobidder", "/search-seo", "/ab-tests", "/reviews", "/leftovers", "/product-cards", "/workspace", "/profile", "/payments", "/support"]


def main():
    target=CACHE/"probe"
    target.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path="C:/Program Files/Google/Chrome/Application/chrome.exe",headless=True)
        page=browser.new_page(viewport={"width":1920,"height":864},reduced_motion="reduce")
        page.goto("http://127.0.0.1:4184/login")
        page.get_by_label("Логин / почта").fill("wb-sim")
        page.get_by_label("Пароль",exact=True).fill("Glado-Simulator-123!")
        page.get_by_role("button",name="Войти",exact=True).click()
        page.wait_for_url("http://127.0.0.1:4184/")
        results={}
        for route in ROUTES:
            path=route+("&" if "?" in route else "?")+"cabinet=1&article=101&period=30"
            page.goto("http://127.0.0.1:4184"+path)
            page.locator("h1").first.wait_for(timeout=30000)
            page.wait_for_timeout(800)
            result=page.evaluate('''() => ({url: location.pathname, headings: [...document.querySelectorAll('h1,h2,h3,summary')].map(e=>e.innerText),buttons: [...document.querySelectorAll('button')].map(e=>({text:e.innerText,aria:e.getAttribute('aria-label'),role:e.getAttribute('role')})), inputs:[...document.querySelectorAll('input,textarea,select')].map(e=>({tag:e.tagName,type:e.type,placeholder:e.placeholder,aria:e.getAttribute('aria-label'),label:e.closest('label')?.innerText})),text:document.body.innerText})''')
            results[route]=result
            page.screenshot(path=str(target/((route.strip('/').replace('/','-') or 'home')+'.png')))
            print(route,result['headings'][:6],flush=True)
        (target/"controls.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf-8")
        browser.close()


if __name__ == "__main__":
    main()
