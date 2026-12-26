"""Record real Grafana/Alertmanager from the isolated monitoring smoke project."""

import argparse
import base64
import json
import time
from pathlib import Path
from playwright.sync_api import sync_playwright
from video_guide.capture import CHROME, fingerprint
from video_guide.runtime import CACHE, ROOT


def main(force=False):
    from video_guide.dependencies import stale,remember
    script=json.loads((ROOT/"video_guide/script.ru.json").read_text(encoding="utf-8"))
    chapter=next((c for c in script["chapters"] if c["id"]=="29-monitoring"),None)
    if chapter is None:
        script=json.loads((ROOT/"video_guide/operator-scenes.ru.json").read_text(encoding="utf-8"))
        chapter=next(c for c in script["chapters"] if c["id"]=="29-monitoring")
    signature=fingerprint(chapter)
    target=CACHE/"captures"/(chapter["id"]+"-"+signature)
    target.mkdir(parents=True,exist_ok=True)
    if (target/"capture.json").exists() and not force and not stale(chapter):
        print("Monitoring chapter already cached")
        return
    stop=CACHE/"monitoring-stop"
    context_file=stop.with_suffix(".json")
    deadline=time.monotonic()+1800
    while not context_file.exists():
        if time.monotonic()>deadline:
            raise RuntimeError("Start scripts/smoke_monitoring.py --pause-for-capture .video-guide/monitoring-stop")
        time.sleep(2)
    urls=json.loads(context_file.read_text())
    result={"chapter":chapter["id"],"signature":signature,"shots":[],"viewport":{"width":1920,"height":864},"errors":[]}
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(executable_path=CHROME,headless=True)
            context=browser.new_context(viewport={"width":1920,"height":864},locale="ru-RU",reduced_motion="reduce")
            response=context.request.post(urls["grafana"]+"/login",data={"user":"glado-admin","password":"isolated-smoke-grafana-password"})
            if not response.ok:
                raise RuntimeError("Cannot log into the isolated Grafana")
            page=context.new_page()
            page.on("pageerror",lambda error:result["errors"].append(str(error)))
            session=context.new_cdp_session(page)
            active={"frames":None,"started":0,"number":0}
            frames_dir=target/"frames";frames_dir.mkdir(exist_ok=True)
            def frame(event):
                if active["frames"] is not None:
                    active["number"]+=1
                    path=frames_dir/f"frame-{active['number']:06}.png"
                    path.write_bytes(base64.b64decode(event["data"]))
                    active["frames"].append({"path":str(path),"time":max(0,event["metadata"]["timestamp"]-active["started"])})
                session.send("Page.screencastFrameAck",{"sessionId":event["sessionId"]})
            session.on("Page.screencastFrame",frame)
            began=time.time()
            routes=[urls["grafana"]+"/d/glado-api/guide?orgId=1&from=now-15m&to=now&kiosk",urls["grafana"]+"/d/glado-workers/guide?orgId=1&from=now-15m&to=now&kiosk",urls["alertmanager"]+"/#/alerts"]
            for index,(shot,url) in enumerate(zip(chapter["shots"],routes)):
                page.goto(url,wait_until="domcontentloaded")
                page.wait_for_timeout(12000)
                # Wait for Grafana queries and the actual canvas, not just titles.
                if index<2:
                    page.get_by_role("button",name="Cancel",exact=True).wait_for(state="hidden",timeout=90000)
                    page.wait_for_timeout(2500)
                    (target/f"{index+1:02}-dom.txt").write_text(page.locator("body").inner_text(),encoding="utf-8")
                    if page.get_by_text("No data",exact=True).count()>6:
                        raise RuntimeError("Grafana panels have no data; inspect the isolated datasource")
                before=target/f"{index+1:02}-before.png";page.screenshot(path=str(before))
                active["started"]=time.time();active["frames"]=[{"path":str(before),"time":0}]
                session.send("Page.startScreencast",{"format":"png","maxWidth":1920,"maxHeight":864,"everyNthFrame":2})
                page.mouse.move(1100,400,steps=15)
                page.mouse.wheel(0,0)
                page.wait_for_timeout(1600)
                reference=target/f"{index+1:02}-{shot['view']}.png";page.screenshot(path=str(reference))
                end=time.time()-active["started"]
                session.send("Page.stopScreencast")
                frames=active["frames"];active["frames"]=None
                frames.append({"path":str(reference),"time":end})
                start=active["started"]-began
                result["shots"].append({"key":chapter["id"]+f"-{index+1:02}","view":shot["view"],"start":start,"end":start+end,"frames":frames,"reference":str(reference),"controls":{"headings":page.locator('h1,h2,h3').all_text_contents()},"actions":[{"op":"live-monitoring","target":shot["view"]}]})
                print("CAPTURE monitoring",shot["view"],"recorded",flush=True)
            result["wall_duration"]=time.time()-began
            active["frames"]=None
            session.remove_listener("Page.screencastFrame",frame)
            context.close();browser.close()
        if result["errors"]:
            raise RuntimeError("Monitoring browser errors: "+str(result["errors"]))
        (target/"capture.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
        remember(chapter)
    finally:
        stop.write_text("Video recording complete\n")


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--force",action="store_true")
    main(force=parser.parse_args().force)
