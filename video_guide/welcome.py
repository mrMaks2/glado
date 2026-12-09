"""A short, reproducible welcome film using the user's existing voice recordings."""

import argparse
import base64
import hashlib
import html
import json
import math
import re
import shutil
import subprocess
import textwrap
import time
import wave
from pathlib import Path

from video_guide.audio import digest,external_audio
from video_guide.render import FFMPEG,render_shot,concatenate,srt_time
from video_guide.runtime import CACHE,ROOT

SPEC=ROOT/"video_guide/welcome.ru.json"
TARGET=ROOT.parent/"GlaDO_welcome_video"
WORK=CACHE/"welcome"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def prepare_audio(spec):
    import numpy as np
    script=json.loads((ROOT/"video_guide/script.ru.json").read_text(encoding="utf-8"))
    sources=external_audio(script)
    folder=TARGET/"source-audio";folder.mkdir(parents=True,exist_ok=True)
    rows=[];transcript=[];timeline=0
    for scene in spec["scenes"]:
        pcm=bytearray();captions=[];origins=[];rate=24000
        for key,number in scene["quotes"]:
            source=sources[key]
            timing=json.loads(Path(source["timing"]).read_text(encoding="utf-8"))
            sentence=timing["sentences"][number]
            previous=timing["sentences"][number-1]["end"] if number else 0
            following=timing["sentences"][number+1]["start"] if number+1<len(timing["sentences"]) else timing["duration"]
            start=max(0,sentence["start"]-.055,(previous+sentence["start"])/2)
            end=min(timing["duration"],sentence["end"]+.09,(sentence["end"]+following)/2)
            with wave.open(source["audio"],"rb") as handle:
                assert (handle.getframerate(),handle.getnchannels(),handle.getsampwidth())==(rate,1,2)
                first=round(start*rate);last=round(end*rate)
                handle.setpos(first);samples=np.frombuffer(handle.readframes(last-first),dtype="<i2").astype(np.float64)
            # Tiny fades remove boundary clicks without changing tempo or voice.
            fade=min(round(rate*.005),len(samples)//2)
            samples[:fade]*=np.linspace(0,1,fade);samples[-fade:]*=np.linspace(1,0,fade)
            position=len(pcm)/(rate*2)
            pcm.extend(samples.astype("<i2").tobytes())
            groups=textwrap.wrap(sentence["text"],width=150,break_long_words=False,break_on_hyphens=False)
            for entry in timing["captions"]:
                if entry["text"] in groups:
                    captions.append({**entry,"start":position+max(0,entry["start"]-first/rate),"end":position+min((last-first)/rate,entry["end"]-first/rate)})
            pcm.extend(b"\0"*(round(rate*.19)*2))
            origins.append({"scene":key,"sentence":number,"text":sentence["text"],"source_sha256":source["audio_sha256"],"start":first/rate,"end":last/rate})
        pcm.extend(b"\0"*(round(rate*.21)*2))
        frames=math.ceil(len(pcm)/(2*rate)*30)
        duration=frames/30
        pcm.extend(b"\0"*(frames*(rate//30)*2-len(pcm)))
        wav=folder/(scene["id"]+".wav")
        with wave.open(str(wav),"wb") as handle:
            handle.setnchannels(1);handle.setsampwidth(2);handle.setframerate(rate);handle.writeframes(bytes(pcm))
        text=" ".join(o["text"] for o in origins)
        assert captions and all(0<=c["start"]<c["end"]<=duration for c in captions),scene["id"]
        timing={"engine":"external","duration":duration,"video_duration":duration,"text":text,"captions":captions,"sentences":captions}
        signature=digest({"wav":sha(wav),"timing":timing,"version":1})
        timing_path=CACHE/"audio"/(signature+".json");timing_path.parent.mkdir(exist_ok=True)
        timing_path.write_text(json.dumps(timing,ensure_ascii=False,indent=2),encoding="utf-8")
        rows.append({**scene,"start":timeline,"duration":duration,"audio":{"signature":signature,"audio":str(wav),"timing":str(timing_path)},"quotes":origins,"text":text})
        transcript.append(text);timeline+=duration
    assert 180<=timeline<=300,("Welcome must stay between 3 and 5 minutes",timeline)
    (TARGET/"GlaDO_welcome_voiceover_ru.txt").write_text("\n\n".join(transcript)+"\n",encoding="utf-8")
    from video_guide.voiceover_text import split_for_tts
    parts=TARGET/"voiceover-parts-10000";parts.mkdir(exist_ok=True)
    for number,part in enumerate(split_for_tts("\n\n".join(transcript)+"\n"),1):
        (parts/f"{number:02}.txt").write_text(part,encoding="utf-8")
    (TARGET/"edit-manifest.json").write_text(json.dumps({"voice":"unaltered excerpts from user-supplied WAV recordings","duration":timeline,"scenes":rows},ensure_ascii=False,indent=2),encoding="utf-8")
    print("WELCOME AUDIO",round(timeline,2),"seconds",len(rows),"scenes",flush=True)
    return rows


def setup_view(page,scene):
    from video_guide.capture import act
    kind=scene.get("setup")
    def click(name):page.get_by_role("button",name=name,exact=True).click(timeout=15000)
    def open_summary(text):
        summary=page.locator("summary").filter(has_text=text).first
        summary.scroll_into_view_if_needed()
        if not summary.evaluate("e=>e.parentElement.open"):summary.click()
    if kind=="funnel":
        click("Показать статистику");page.locator(".funnel-scroll table").wait_for(timeout=20000)
    elif kind=="daily":
        page.get_by_role("combobox",name="Артикулы товаров").fill("101")
        page.get_by_role("option",name=__import__('re').compile(r"\b101\b")).first.click()
        page.locator("h1").click()
        from datetime import date
        for label,offset in [("Дата начала",-7),("Дата окончания",-1)]:
            act(page,{"op":"date","role":"button","name":label,"offset":offset},{"today":date.today().isoformat()})
        click("Показать статистику");page.locator("table.worksheet").wait_for(timeout=20000)
    elif kind=="economics":
        click("Рассчитать");page.locator(".unit-kpi-grid").scroll_into_view_if_needed()
    elif kind=="finance":
        open_summary("Сверка с финансовым отчётом WB");click("Показать финансовые операции")
        page.get_by_role("heading",name="Почему суммы отличаются").wait_for(timeout=20000)
        page.get_by_role("heading",name="Почему суммы отличаются").scroll_into_view_if_needed()
    elif kind=="strategy":
        page.locator(".commercial-strategy").wait_for(timeout=15000)
        open_summary("Общие ограничения цены, рекламы и запаса")
        page.locator(".commercial-strategy").scroll_into_view_if_needed()
    elif kind in ["tasks","team","safety"]:
        target={"tasks":"Задачи","team":"Команда","safety":"Безопасность автоматизаций"}[kind]
        heading=page.get_by_role("heading",name=__import__('re').compile(target,__import__('re').I)).first
        if heading.count():heading.scroll_into_view_if_needed()
        else:page.mouse.wheel(0,800)
    elif kind=="content":
        click("Найти товар");page.locator(".product-history-table").wait_for(timeout=25000)
        page.locator(".product-grid").first.scroll_into_view_if_needed()
    elif kind=="stocks":click("Сформировать отчет")
    elif kind=="purchase":
        open_summary("План закупки с бюджетом и сроками поставки")
        page.locator(".panel > .disclosure").first.scroll_into_view_if_needed()
    elif kind=="support":
        conversation=page.locator(".support-conversation-card").first
        if conversation.count():conversation.click()
    elif kind=="account":
        page.get_by_role("button",name="Переключить аккаунт").click()
    elif kind=="ads":
        page.locator(".autobidder-main-filters").scroll_into_view_if_needed()
    elif kind=="experiments":
        first=page.locator(".ab-test-list-item").first
        first.wait_for(timeout=15000);first.click()
    page.wait_for_timeout(650)


def capture_directory(scene,source_hash):
    suffix="-v"+str(scene["capture_version"]) if scene.get("capture_version") else ""
    return WORK/"captures"/(scene["id"]+"-"+source_hash+suffix)


def capture(rows):
    from playwright.sync_api import sync_playwright
    from video_guide.capture import CHROME,login,install_cursor
    frontend=ROOT.parent/"glado-frontend"
    source_hash=digest({str(p.relative_to(frontend)):sha(p) for p in (frontend/"src").rglob("*") if p.suffix in [".jsx",".css",".js"]})
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=CHROME,headless=True)
        context=browser.new_context(viewport={"width":1920,"height":864},locale="ru-RU")
        page=context.new_page();login(page)
        for scene in rows:
            destination=capture_directory(scene,source_hash);destination.mkdir(parents=True,exist_ok=True)
            ready=destination/"capture.json"
            if ready.exists():
                print("WELCOME CAPTURE",scene["id"],"cached",flush=True);continue
            page.set_viewport_size({"width":430 if scene.get("mobile") else 1920,"height":864})
            if scene.get("anonymous"):context.clear_cookies()
            page.goto("http://127.0.0.1:4184"+scene["route"],wait_until="domcontentloaded")
            page.locator("h1").first.wait_for(timeout=30000);page.wait_for_timeout(1000)
            errors=[]
            handler=lambda error:errors.append(str(error))
            page.on("pageerror",handler)
            try:setup_view(page,scene)
            except Exception as error:
                page.screenshot(path=str(destination/"failed.png"))
                raise RuntimeError(scene["id"]+": "+str(error)) from error
            install_cursor(page)
            first=destination/"first.png";page.screenshot(path=str(first))
            frames=[{"path":str(first),"time":0}]
            session=context.new_cdp_session(page);started=time.time();number=0
            def frame(event):
                nonlocal number
                number+=1;path=destination/f"frame-{number:04}.png"
                path.write_bytes(base64.b64decode(event["data"]))
                frames.append({"path":str(path),"time":max(0,event["metadata"]["timestamp"]-started)})
                session.send("Page.screencastFrameAck",{"sessionId":event["sessionId"]})
            session.on("Page.screencastFrame",frame)
            session.send("Page.startScreencast",{"format":"png","maxWidth":1920,"maxHeight":864,"everyNthFrame":8})
            page.wait_for_timeout(800)
            if scene.get("mobile"):
                page.get_by_role("button",name="Сменить тему").click()
                page.wait_for_timeout(700)
            elif scene.get("setup")!="account":
                page.mouse.move(1600,580,steps=12);page.mouse.wheel(0,240);page.wait_for_timeout(1000)
            session.send("Page.stopScreencast");session.detach()
            last=destination/"reference.png";page.screenshot(path=str(last))
            elapsed=time.time()-started
            frames.append({"path":str(last),"time":elapsed})
            assert not errors,errors
            item={"source_hash":source_hash,"errors":errors,"shots":[{"key":scene["id"],"view":"overview","start":0,"end":elapsed,"frames":frames,"reference":str(last)}]}
            ready.write_text(json.dumps(item,ensure_ascii=False,indent=2),encoding="utf-8")
            page.remove_listener("pageerror",handler)
            if scene.get("mobile"):
                page.evaluate("localStorage.setItem('glado.theme','light')")
            print("WELCOME CAPTURE",scene["id"],len(frames),"frames",flush=True)
        browser.close()
    return source_hash


def build(spec,rows,source_hash):
    rendered=[];srt=[];elapsed=0;metadata=";FFMETADATA1\ntitle=Добро пожаловать в GlaDO\nartist=GlaDO\n"
    refs=TARGET/"references";refs.mkdir(exist_ok=True)
    with wave.open(str(TARGET/"GlaDO_welcome_voice_ru.wav"),"wb") as master:
        master.setnchannels(1);master.setsampwidth(2);master.setframerate(24000)
        for number,scene in enumerate(rows,1):
            chapter={"id":scene["id"],"title":scene["title"],"eyebrow":"GlaDO / ЗНАКОМСТВО С СЕРВИСОМ","badge":"ДЕМОНСТРАЦИОННЫЕ ДАННЫЕ"}
            shot={"view":"overview","caption":"  ·  ".join(scene["points"])}
            captured=json.loads((capture_directory(scene,source_hash)/"capture.json").read_text(encoding="utf-8"))
            clip=render_shot(chapter,shot,0,captured,scene["audio"]);rendered.append(clip)
            for caption in clip["captions"]:srt.append({**caption,"start":caption["start"]+elapsed,"end":caption["end"]+elapsed})
            metadata+=f"\n[CHAPTER]\nTIMEBASE=1/1000\nSTART={round(elapsed*1000)}\nEND={round((elapsed+clip['duration'])*1000)}\ntitle={scene['title']}\n"
            elapsed+=clip["duration"]
            with wave.open(scene["audio"]["audio"],"rb") as source:master.writeframes(source.readframes(source.getnframes()))
            shutil.copyfile(clip["reference"],refs/(scene["id"]+".png"))
    subtitle=TARGET/"GlaDO_welcome_ru.srt"
    subtitle.write_text("\n\n".join(f"{i+1}\n{srt_time(c['start'])} --> {srt_time(c['end'])}\n{c['text']}" for i,c in enumerate(srt))+"\n",encoding="utf-8")
    (TARGET/"GlaDO_welcome_ru.vtt").write_text("WEBVTT\n\n"+"\n\n".join(f"{srt_time(c['start']).replace(',','.')} --> {srt_time(c['end']).replace(',','.')}\n{c['text']}" for c in srt)+"\n",encoding="utf-8")
    meta=TARGET/"chapters.ffmetadata";meta.write_text(metadata,encoding="utf-8")
    movie=TARGET/"GlaDO_welcome_ru.mp4"
    concatenate([r["path"] for r in rendered],movie,meta,subtitle,master_audio=TARGET/"GlaDO_welcome_voice_ru.wav",duration=elapsed,clip_durations=[r["duration"] for r in rendered])
    (TARGET/"timeline.json").write_text(json.dumps({"video":movie.name,"duration":elapsed,"scenes":[{"id":s["id"],"title":s["title"],"start":s["start"],"end":s["start"]+s["duration"],"text":s["text"]} for s in rows]},ensure_ascii=False,indent=2),encoding="utf-8")
    (WORK/"render-index.json").write_text(json.dumps(rendered,ensure_ascii=False,indent=2),encoding="utf-8")
    buttons="".join(f'<button onclick="jump({s["start"]})"><small>{srt_time(s["start"]).split(",")[0]}</small>{html.escape(s["title"])}</button>' for s in rows)
    vtt=(TARGET/"GlaDO_welcome_ru.vtt").read_text(encoding="utf-8")
    page=f'''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Добро пожаловать в GlaDO</title><style>body{{margin:0;background:#1e1b2e;color:#fff;font:16px Segoe UI,Arial}}main{{max-width:1450px;margin:40px auto;padding:0 24px}}h1{{font-size:36px}}.tag,a,small{{color:#ffb5e5}}.layout{{display:grid;grid-template-columns:1fr 320px;gap:24px}}video{{width:100%;border-radius:16px;background:#141b2e}}nav{{max-height:72vh;overflow:auto}}button{{display:block;width:100%;border:1px solid #494052;border-radius:10px;padding:12px;margin-bottom:8px;background:#292537;color:#fff;text-align:left;cursor:pointer}}small{{display:block;margin-bottom:4px}}@media(max-width:900px){{.layout{{display:block}}nav{{margin-top:24px;max-height:none}}}}</style><main><div class="tag">GlaDO · ЗНАКОМСТВО С СЕРВИСОМ</div><h1>От данных — к решениям</h1><p>Короткий обзор возможностей с вашей озвучкой.</p><div class="layout"><section><video id="guide" src="{movie.name}" controls playsinline preload="metadata"></video><p><a href="{movie.name}">Скачать видео</a> · <a href="GlaDO_welcome_voiceover_ru.txt">Текст озвучки</a></p></section><nav>{buttons}</nav></div></main><script>const v=document.getElementById('guide');function jump(t){{v.currentTime=t;v.play()}}const track=document.createElement('track');track.kind='subtitles';track.label='Русский';track.srclang='ru';track.src=URL.createObjectURL(new Blob([{json.dumps(vtt,ensure_ascii=False)}],{{type:'text/vtt'}}));v.append(track);</script></html>'''
    (TARGET/"index.html").write_text(page,encoding="utf-8")
    shutil.copyfile(SPEC,TARGET/"welcome.ru.json")
    shutil.copyfile(ROOT/"video_guide/WELCOME.txt",TARGET/"README.txt")
    print("WELCOME MOVIE READY",round(elapsed,2),"seconds",flush=True)


def verify():
    from video_guide.quality import atoms
    timeline=json.loads((TARGET/"timeline.json").read_text(encoding="utf-8"))
    edit=json.loads((TARGET/"edit-manifest.json").read_text(encoding="utf-8"))
    movie=TARGET/timeline["video"]
    report={"status":"running","audience":"seller","voice":"original user-supplied recordings, sentence excerpts","tts_calls":0,"voice_conversion":False}
    try:
        assert 180<=timeline["duration"]<=300
        assert len(timeline["scenes"])==24
        probe=subprocess.run([FFMPEG,"-hide_banner","-i",str(movie)],capture_output=True,text=True,encoding="utf-8",errors="replace").stderr
        (TARGET/"media-info.txt").write_text(probe,encoding="utf-8")
        for value in ["1920x1080","30 fps","Video: h264","Audio: aac","48000 Hz","(rus)","mov_text"]:assert value in probe,value
        assert "Referenced QT chapter track not found" not in probe
        assert len(re.findall(r"Chapter #0:\d+:",probe))==24
        layout=atoms(movie);assert layout.index("moov")<layout.index("mdat")
        text=(TARGET/"GlaDO_welcome_voiceover_ru.txt").read_text(encoding="utf-8")
        for part in (TARGET/"voiceover-parts-10000").glob("*.txt"):
            assert len(part.read_text(encoding="utf-8").encode("utf-16-le"))//2<=10000
        previous=0
        for entry in re.findall(r"(\d{2}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2}):(\d{2}):(\d{2}),(\d{3})",(TARGET/"GlaDO_welcome_ru.srt").read_text(encoding="utf-8")):
            h,m,s,ms,H,M,S,MS=map(int,entry)
            start=h*3600+m*60+s+ms/1000;end=H*3600+M*60+S+MS/1000
            assert previous<=start<end<=timeline["duration"]+.01,(previous,start,end)
            previous=end
        print("WELCOME QA decoding complete film",flush=True)
        result=subprocess.run([FFMPEG,"-nostdin","-v","error","-xerror","-threads","4","-i",str(movie),"-map","0:v:0","-map","0:a:0","-f","null","-"],capture_output=True,text=True,encoding="utf-8",check=True)
        assert not result.stderr.strip(),result.stderr
        print("WELCOME QA narration loudness",flush=True)
        result=subprocess.run([FFMPEG,"-hide_banner","-nostdin","-nostats","-i",str(movie),"-vn","-af","loudnorm=I=-16:TP=-1.5:LRA=7:print_format=json","-f","null","-"],capture_output=True,text=True,encoding="utf-8",check=True).stderr
        loudness=json.loads(result[result.rfind('{'):result.rfind('}')+1])
        assert -18<float(loudness["input_i"])<-14,loudness
        assert float(loudness["input_tp"])<-.2,loudness
        from playwright.sync_api import sync_playwright
        from video_guide.capture import CHROME
        errors=[]
        with sync_playwright() as p:
            browser=p.chromium.launch(executable_path=CHROME,headless=True)
            page=browser.new_page(viewport={"width":1440,"height":1000})
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto((TARGET/"index.html").as_uri())
            page.wait_for_function("document.querySelector('video').readyState>=1")
            assert page.locator("nav button").count()==24
            page.locator("nav button").nth(12).click()
            page.wait_for_function("t=>{const v=document.querySelector('video');return !v.seeking&&v.readyState>=2&&Math.abs(v.currentTime-t)<2}",arg=timeline["scenes"][12]["start"])
            page.locator("video").evaluate("v=>v.pause()")
            page.screenshot(path=str(TARGET/"player-preview.png"))
            browser.close()
        assert not errors,errors
        report.update(status="passed",duration_seconds=timeline["duration"],scenes=24,chapter_markers=24,
            resolution="1920x1080",fps=30,faststart=True,full_decode="passed",offline_player="passed",javascript_errors=errors,
            narration_loudness={k:loudness[k] for k in ["input_i","input_tp","input_lra"]},
            quoted_sentences=sum(len(s["quotes"]) for s in edit["scenes"]),text_characters=len(text),
            technical_chapters_excluded=True,video_sha256=sha(movie),size_bytes=movie.stat().st_size)
        print("WELCOME QA PASS",round(timeline["duration"],2),"seconds",flush=True)
    finally:
        (TARGET/"quality-report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


def main():
    parser=argparse.ArgumentParser();parser.add_argument("--audio-only",action="store_true");parser.add_argument("--verify",action="store_true");parser.add_argument("--external-server",action="store_true",help="Use an already running sandbox on 127.0.0.1:4184");args=parser.parse_args()
    if args.verify:
        verify();return
    TARGET.mkdir(exist_ok=True);WORK.mkdir(parents=True,exist_ok=True)
    spec=json.loads(SPEC.read_text(encoding="utf-8"));rows=prepare_audio(spec)
    if not args.audio_only:
        if args.external_server:
            source_hash=capture(rows);build(spec,rows,source_hash)
        else:
            from datetime import date
            from video_guide.runtime import stack
            sandbox=CACHE/"welcome-runtime"/date.today().isoformat()
            with stack(sandbox,initialize=not (sandbox/"context.json").exists()):
                source_hash=capture(rows);build(spec,rows,source_hash)


if __name__=="__main__":main()
