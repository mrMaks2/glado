"""Render original SVG product illustrations; no third-party stock photographs."""

from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
PALETTE = [("#ede8df", "MILK"), ("#45474c", "GRAPHITE"), ("#a3b3a5", "SAGE"), ("#b0c2d0", "SKY"), ("#b4a2c6", "LILAC"), ("#c8af97", "SAND")]


def main():
    target=ROOT/"assets"
    target.mkdir(exist_ok=True)
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(executable_path="C:/Program Files/Google/Chrome/Application/chrome.exe",headless=True)
        page=browser.new_page(viewport={"width":700,"height":900},device_scale_factor=1)
        for index,(color,name) in enumerate(PALETTE):
            svg=f'''<svg xmlns="http://www.w3.org/2000/svg" width="700" height="900" viewBox="0 0 700 900">
<defs><linearGradient id="bg" x2="1" y2="1"><stop stop-color="#f9f7f2"/><stop offset="1" stop-color="#e5e0d8"/></linearGradient>
<linearGradient id="cloth" x2=".8" y2="1"><stop stop-color="{color}"/><stop offset=".8" stop-color="{color}"/><stop offset="1" stop-color="#d4ccc0"/></linearGradient>
<filter id="shadow"><feDropShadow dx="0" dy="18" stdDeviation="17" flood-color="#554c40" flood-opacity=".2"/></filter></defs>
<rect width="700" height="900" fill="url(#bg)"/><circle cx="610" cy="180" r="210" fill="#fff" opacity=".35"/>
<text x="52" y="78" font-family="Arial" font-size="36" letter-spacing="9" fill="#303b3c">VERA</text>
<text x="54" y="112" font-family="Arial" font-size="12" letter-spacing="5" fill="#6c7370">STUDIO · ESSENTIALS</text>
<g filter="url(#shadow)" transform="translate(0 20) rotate({-4 if index%2 else 4} 350 470)">
<path d="M234 251 L290 225 Q350 278 410 225 L466 251 L559 339 L495 422 L452 387 L452 686 Q350 716 248 686 L248 387 L205 422 L141 339 Z" fill="url(#cloth)" stroke="#000" stroke-opacity=".06" stroke-width="2"/>
<path d="M290 225 Q350 280 410 225 L400 250 Q350 302 300 250 Z" fill="#000" opacity=".09"/>
<path d="M254 671 Q350 696 446 671 M160 342 L208 397 M492 397 L540 342" stroke="#fff" stroke-opacity=".45" stroke-width="3" fill="none"/>
<path d="M264 400 Q274 524 264 654 M435 400 Q424 550 439 660" stroke="#000" opacity=".035" stroke-width="12" fill="none"/>
</g><rect x="53" y="759" width="594" height="1" fill="#bec3bc"/>
<text x="54" y="806" font-family="Arial" font-size="18" letter-spacing="3" fill="#394444">100% COTTON</text>
<text x="54" y="844" font-family="Arial" font-size="12" letter-spacing="4" fill="#707b76">EVERYDAY COMFORT · {name}</text>
</svg>'''
            (target/f"product-{index}.svg").write_text(svg,encoding="utf-8")
            page.set_content(svg)
            page.screenshot(path=str(target/f"product-{index}.png"))
        browser.close()
    print("Rendered six original product reference illustrations.")


if __name__ == "__main__":
    main()
