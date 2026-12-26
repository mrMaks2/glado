"""Capture real UI actions; recipes never intercept or replace HTTP responses."""

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from datetime import date, timedelta
from contextlib import closing
from pathlib import Path

from playwright.sync_api import sync_playwright
from video_guide.audio import digest
from video_guide.runtime import CACHE, ROOT, stack

CHROME="C:/Program Files/Google/Chrome/Application/chrome.exe"


def fingerprint(chapter, recipes=None):
    frontend=ROOT.parent/"glado-frontend"
    sources=["src/App.jsx","src/components/AuthenticatedLayout.jsx","src/components/ui.jsx","src/styles.css","src/ui-foundation.css",*chapter.get("source",[])]
    state={str(path):hashlib.sha256((frontend/path).read_bytes()).hexdigest() for path in sources if (frontend/path).is_file()}
    if recipes is None:
        recipes=json.loads((ROOT/"video_guide/recipes.json").read_text(encoding="utf-8"))
    state["recipes"]=digest(recipes.get(chapter["id"],{}))
    state["seed"]=hashlib.sha256((ROOT/"video_guide/seed.py").read_bytes()).hexdigest()
    return digest({"id":chapter["id"],"route":chapter["route"],"shots":[s["view"] for s in chapter["shots"]],"sources":state,"viewport":[1920,864],"version":4})


def login(page,username="wb-sim"):
    page.goto("http://127.0.0.1:4184/login",wait_until="domcontentloaded")
    page.get_by_label("Логин / почта").fill(username)
    page.get_by_label("Пароль",exact=True).fill("Glado-Simulator-123!")
    page.get_by_role("button",name="Войти",exact=True).click()
    page.wait_for_url("http://127.0.0.1:4184/",timeout=30000)
    page.locator("h1").first.wait_for(timeout=30000)


def locator(page,action):
    page=page.locator(action["scope"]) if action.get("scope") else page
    if "css" in action:
        value=page.locator(action["css"])
    elif "label" in action:
        value=page.get_by_label(action["label"],exact=action.get("exact",True))
    elif "role" in action:
        name=re.compile(action["name"]) if action.get("regex") else action["name"]
        value=page.get_by_role(action["role"],name=name,exact=action.get("exact",True))
    else:
        value=page.get_by_text(action["text"],exact=action.get("exact",True))
    return value.nth(action.get("nth",0))


def point(page,element):
    element.scroll_into_view_if_needed(timeout=15000)
    box=element.bounding_box()
    if box:
        page.mouse.move(box["x"]+box["width"]/2,box["y"]+box["height"]/2,steps=16)
        page.wait_for_timeout(220)


def act(page,action,variables):
    op=action["op"]
    if op=="goto":
        route=action["url"].format(**variables)
        page.goto("http://127.0.0.1:4184"+route,wait_until="domcontentloaded")
        page.locator("h1").first.wait_for(timeout=30000)
        page.wait_for_timeout(900)
        return
    if op=="pause":
        page.wait_for_timeout(action.get("ms",500));return
    if op=="settle":
        page.wait_for_timeout(500)
        for progress in page.locator(".operation-progress").all():
            progress.wait_for(state="hidden",timeout=90000)
        page.wait_for_timeout(800)
        return
    if op=="wheel":
        page.mouse.wheel(0,action.get("dy",500));page.wait_for_timeout(700);return
    if op=="control":
        response=page.request.post("http://127.0.0.1:8109/__control/"+action["action"],headers={"X-Simulator-Key":"video-guide-isolated-control-key-123456"},data=action.get("data",{}))
        if not response.ok:
            raise RuntimeError("Simulator control failed")
        return
    if op=="clear-cache":
        page.evaluate("() => {for(const key of Object.keys(sessionStorage))sessionStorage.removeItem(key)}")
        return
    if op=="login":
        page.context.clear_cookies()
        login(page,action.get("user","wb-sim"))
        return
    if op=="anonymous":
        page.context.clear_cookies()
        return
    if op=="date":
        page.keyboard.press("Escape")
        page.locator("h1").first.click()
        button=locator(page,action)
        point(page,button);button.click()
        current=date.fromisoformat(variables["today"])
        wanted=current+timedelta(days=action.get("offset",0))
        delta=(current.year-wanted.year)*12+current.month-wanted.month
        for _ in range(abs(delta)):
            page.get_by_role("button",name="Предыдущий месяц" if delta>0 else "Следующий месяц",exact=True).click()
        months=("января","февраля","марта","апреля","мая","июня","июля","августа","сентября","октября","ноября","декабря")
        page.get_by_role("gridcell",name=re.compile(f"^{wanted.day} {months[wanted.month-1]} {wanted.year}")).click()
        page.wait_for_timeout(400)
        return
    element=locator(page,action)
    element.wait_for(state="visible",timeout=20000)
    if op=="wait":
        return
    point(page,element)
    if op=="click":
        element.click(timeout=20000)
    elif op=="open":
        if not element.evaluate("e=>e.closest('details').open"):
            element.click()
    elif op=="fill":
        element.fill(str(action["value"]).format(**variables))
    elif op=="check":
        element.set_checked(action.get("checked",True))
    elif op=="select":
        tag=element.evaluate("e=>e.tagName")
        if tag=="SELECT":
            element.select_option(label=action["value"])
        else:
            element.click()
            option=page.get_by_role("option",name=action["value"],exact=True).last
            option.wait_for(state="visible",timeout=15000)
            point(page,option);option.click()
    elif op=="scroll":
        element.evaluate("e=>e.scrollIntoView({behavior:'smooth',block:'start'})")
        page.wait_for_timeout(700)
        page.mouse.wheel(0,-95)
        page.wait_for_timeout(500)
    elif op=="upload":
        element.set_input_files(variables[action["file"]])
    else:
        raise ValueError("Unknown recording operation: "+op)
    page.wait_for_timeout(action.get("after",650))


def install_cursor(page):
    page.evaluate('''() => {
      if(document.getElementById('guide-cursor'))return;
      const e=document.createElement('div');e.id='guide-cursor';
      Object.assign(e.style,{position:'fixed',width:'34px',height:'34px',border:'2px solid #ff88dd',background:'rgba(255,136,221,.12)',borderRadius:'50%',pointerEvents:'none',zIndex:'2147483647',transform:'translate(-50%,-50%)',left:'1850px',top:'800px',boxShadow:'0 0 0 5px rgba(255,136,221,.06)'});
      document.body.append(e);document.addEventListener('mousemove',event=>{e.style.left=event.clientX+'px';e.style.top=event.clientY+'px'});
      document.addEventListener('mousedown',()=>e.style.background='rgba(255,136,221,.45)');document.addEventListener('mouseup',()=>e.style.background='rgba(255,136,221,.12)');
    }''')


def clone_database(source,destination):
    with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro",uri=True)) as src:
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)


def capture_chapter(browser,chapter,recipes,base, *, force=False):
    from video_guide.dependencies import stale,remember
    signature=fingerprint(chapter, recipes)
    target=CACHE/"captures"/(chapter["id"]+"-"+signature)
    metadata_file=target/"capture.json"
    if metadata_file.exists() and not force and not stale(chapter):
        print("CAPTURE",chapter["id"],"cached",flush=True)
        return json.loads(metadata_file.read_text(encoding="utf-8"))
    target.mkdir(parents=True,exist_ok=True)
    run=target/"runtime"
    run.mkdir(exist_ok=True)
    for name in ("glado.sqlite3","simulator.sqlite3"):
        clone_database(base/name,run/name)
    variables=json.loads((base/"context.json").read_text())
    variables["financial_file"]=str(base/"financial-import.json")
    variables["product_image"]=str(ROOT/"video_guide/assets/product-2.png")
    metadata={"chapter":chapter["id"],"signature":signature,"recipe_sha256":digest(recipes.get(chapter["id"],{})),"shots":[],"errors":[]}
    # Browser startup is slower while Grafana/DB migrations share this computer.
    os.environ["WB_DOM_PAGE_TIMEOUT"]="8"
    os.environ["WB_REPRICER_DOM_ATTEMPTS"]="2"
    with stack(run):
        mobile=chapter["id"]=="27-mobile"
        viewport={"width":430 if mobile else 1920,"height":864}
        context=browser.new_context(viewport=viewport,reduced_motion="reduce",locale="ru-RU",device_scale_factor=1)
        started=time.time()
        page=context.new_page()
        session=context.new_cdp_session(page)
        active={"frames":None,"started":0,"number":0}
        frames_dir=target/"frames"
        frames_dir.mkdir(exist_ok=True)
        def frame(event):
            if active["frames"] is not None:
                active["number"]+=1
                path=frames_dir/f"frame-{active['number']:06}.png"
                path.write_bytes(base64.b64decode(event["data"]))
                active["frames"].append({"path":str(path),"time":max(0,event["metadata"]["timestamp"]-active["started"])})
            session.send("Page.screencastFrameAck",{"sessionId":event["sessionId"]})
        session.on("Page.screencastFrame",frame)
        page.on("pageerror",lambda error:metadata["errors"].append(str(error)))
        page.on("response",lambda response:metadata["errors"].append(f"HTTP {response.status}: {response.url}") if response.status>=500 else None)
        try:
            username="guide-admin" if chapter["id"]=="28-operator" else "wb-sim"
            login(page,username)
            entry=recipes.get(chapter["id"],{})
            if mobile:
                # The menu becomes available only after bootstrap is settled.
                page.wait_for_timeout(800)
            route=chapter["route"]
            if not route.startswith("/"):
                raise ValueError("External monitoring chapter uses the observability recorder")
            article="&article=101" if route in {"/unit-economics","/repricer","/product-cards"} else ""
            act(page,{"op":"goto","url":route+f"?cabinet={variables['cabinet']}"+article},variables)
            for action in entry.get("setup",[]):
                act(page,action,variables)
            for index,shot in enumerate(chapter["shots"]):
                recipe=entry.get("views",{}).get(shot["view"],{})
                for action in recipe.get("prepare",[]):
                    act(page,action,variables)
                install_cursor(page)
                beginning=target/f"{index+1:02}-before.png"
                page.screenshot(path=str(beginning))
                active["started"]=time.time()
                active["frames"]=[{"path":str(beginning),"time":0}]
                session.send("Page.startScreencast",{"format":"png","maxWidth":viewport["width"],"maxHeight":viewport["height"],"everyNthFrame":2})
                start=active["started"]-started
                for action in recipe.get("actions",[]):
                    act(page,action,variables)
                for progress in page.locator(".operation-progress").all():
                    progress.wait_for(state="hidden",timeout=90000)
                page.wait_for_timeout(1100)
                screenshot=target/f"{index+1:02}-{shot['view']}.png"
                page.screenshot(path=str(screenshot))
                end=time.time()-active["started"]
                session.send("Page.stopScreencast")
                frames=active["frames"]
                active["frames"]=None
                frames.append({"path":str(screenshot),"time":end})
                controls=page.evaluate("() => ({headings:[...document.querySelectorAll('h1,h2,h3,summary')].map(e=>e.innerText),buttons:[...document.querySelectorAll('button')].map(e=>e.innerText||e.getAttribute('aria-label')).filter(Boolean)})")
                metadata["shots"].append({"key":chapter["id"]+f"-{index+1:02}","view":shot["view"],"start":round(start,3),"end":round(start+end,3),"frames":frames,"reference":str(screenshot),"controls":controls,"actions":recipe.get("actions",[])})
                print("CAPTURE",chapter["id"],shot["view"],"recorded",flush=True)
            metadata["wall_duration"]=time.time()-started
            metadata["viewport"]=viewport
        except Exception:
            page.screenshot(path=str(target/"failed.png"))
            (target/"failed-dom.txt").write_text(page.locator("body").inner_text(),encoding="utf-8")
            raise
        finally:
            active["frames"]=None
            session.remove_listener("Page.screencastFrame",frame)
            context.close()
    if metadata["errors"]:
        raise RuntimeError("JavaScript errors during recording: "+str(metadata["errors"]))
    metadata_file.write_text(json.dumps(metadata,ensure_ascii=False,indent=2),encoding="utf-8")
    remember(chapter)
    return metadata


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--chapters",nargs="*")
    parser.add_argument("--base",type=Path,default=CACHE/"base-v3")
    parser.add_argument("--force",action="store_true")
    args=parser.parse_args()
    script=json.loads((ROOT/"video_guide/script.ru.json").read_text(encoding="utf-8"))
    recipes=json.loads((ROOT/"video_guide/recipes.json").read_text(encoding="utf-8"))
    results={}
    failures={}
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(executable_path=CHROME,headless=True,args=["--force-color-profile=srgb"])
        for chapter in script["chapters"]:
            if args.chapters and chapter["id"] not in args.chapters:
                continue
            if chapter["id"]=="29-monitoring":
                continue
            try:
                results[chapter["id"]]=capture_chapter(browser,chapter,recipes,args.base,force=args.force)
            except Exception as error:
                failures[chapter["id"]]=str(error)
                print("CAPTURE FAILED",chapter["id"],str(error)[:350],flush=True)
        browser.close()
    (CACHE/"capture-index.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf-8")
    (CACHE/"capture-failures.json").write_text(json.dumps(failures,ensure_ascii=False,indent=2),encoding="utf-8")
    if failures:
        raise SystemExit(f"Capture failed for {list(failures)}; inspect failed-dom.txt and references")


if __name__ == "__main__":
    main()
