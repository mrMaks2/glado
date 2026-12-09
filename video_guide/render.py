"""Incremental H.264/AAC editing with Russian captions, chapters and references."""

import argparse
import html
import json
import math
import re
import shutil
import subprocess
import textwrap
import time
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import imageio_ffmpeg

from video_guide.audio import digest
from video_guide.runtime import CACHE, ROOT

FFMPEG=imageio_ffmpeg.get_ffmpeg_exe()
OUTPUT=ROOT.parent/"GlaDO_video_guide"
FONT_LOCK=threading.Lock()


def run(arguments,log):
    with Path(log).open("w",encoding="utf-8") as output:
        subprocess.run([FFMPEG,"-hide_banner","-nostdin",*map(str,arguments)],cwd=ROOT,stdout=output,stderr=subprocess.STDOUT,check=True)


def media_duration(path):
    result=subprocess.run([FFMPEG,"-hide_banner","-i",str(path)],capture_output=True,text=True,encoding="utf-8",errors="replace")
    match=re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)",result.stderr)
    if not match:
        raise ValueError("Cannot determine video duration: "+str(path))
    return int(match[1])*3600+int(match[2])*60+float(match[3])


def ass_time(seconds):
    centiseconds=round(seconds*100)
    return f"{centiseconds//360000}:{centiseconds//6000%60:02}:{centiseconds//100%60:02}.{centiseconds%100:02}"


def srt_time(seconds):
    ms=round(seconds*1000)
    return f"{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02},{ms%1000:03}"


def captions(timing,offset=.45):
    if "captions" in timing:
        return [{**c,"start":c["start"]+offset,"end":c["end"]+offset} for c in timing["captions"]]
    result=[]
    for sentence in timing["sentences"]:
        groups=textwrap.wrap(sentence["text"],width=150,break_long_words=False,break_on_hyphens=False)
        total=sum(len(group) for group in groups)
        elapsed=sentence["start"]+offset
        for group in groups:
            duration=(sentence["end"]-sentence["start"])*len(group)/max(1,total)
            result.append({"start":elapsed,"end":elapsed+duration,"text":group})
            elapsed+=duration
    return result


def render_signature(chapter,shot,capture,audio_signature):
    value={"capture":digest(capture),"recorded":shot["view"],"audio":audio_signature,"title":chapter["title"],"caption":shot["caption"],"version":6,"branding":"seller-guide-v1"}
    if chapter.get("eyebrow") or chapter.get("badge"):
        value["custom_branding"]={"eyebrow":chapter.get("eyebrow"),"badge":chapter.get("badge")}
    recorded=next(s for s in capture["shots"] if s["view"]==shot["view"])
    timing_file=CACHE/"audio"/(audio_signature+".json")
    if timing_file.exists():
        timing=json.loads(timing_file.read_text(encoding="utf-8"))
        if timing.get("engine")=="external":
            value["synchronization"]="continuous-supplied-audio-v1"
        if recorded["end"]-recorded["start"]>timing["duration"]+.55:
            value["editing"]="waits-fit-narration-v1"
    return digest(value)


def render_shot(chapter,shot,index,capture,audio):
    timing=json.loads(Path(audio["timing"]).read_text(encoding="utf-8"))
    recorded=capture["shots"][index]
    length=recorded["end"]-recorded["start"]
    compressed=length>timing["duration"]+.55
    action_scale=min(1,max(1,timing["duration"]-2)/length) if compressed else 1
    length*=action_scale
    # 16 video frames == 25 AAC frames at 48 kHz: stable concatenation boundaries.
    supplied=timing.get("engine")=="external"
    duration=timing["video_duration"] if supplied else math.ceil(max(timing["duration"]+.95,length+.4)/(16/30))*(16/30)
    signature=render_signature(chapter,shot,capture,audio["signature"])
    target=CACHE/"render"/signature
    target.mkdir(parents=True,exist_ok=True)
    output=target/"scene.mp4"
    subtitle_entries=captions(timing,offset=0 if supplied else .45)
    if output.exists() and (target/"ready.json").exists():
        print("RENDER",recorded["key"],"cached",flush=True)
        return {"key":recorded["key"],"path":str(output),"duration":duration,"captions":subtitle_entries,"reference":recorded["reference"],"signature":signature}
    fonts=CACHE/"fonts"
    fonts.mkdir(exist_ok=True)
    with FONT_LOCK:
        for name in ("segoeui.ttf","segoeuib.ttf"):
            destination=fonts/name
            if not destination.exists():
                shutil.copyfile(Path("C:/Windows/Fonts")/name,destination)
    (target/"title.txt").write_text(chapter["title"],encoding="utf-8")
    (target/"eyebrow.txt").write_text(chapter.get("eyebrow","GlaDO  /  ВИДЕОИНСТРУКЦИЯ ДЛЯ ПРОДАВЦА"),encoding="utf-8")
    (target/"caption.txt").write_text(shot["caption"],encoding="utf-8")
    (target/"badge.txt").write_text(chapter.get("badge") or ("УЧЕБНЫЙ КОНТУР · ОЖИДАНИЕ СОКРАЩЕНО" if compressed else "УЧЕБНЫЙ КОНТУР"),encoding="utf-8")
    style="""[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Segoe UI,28,&H00FFFFFF,&H000000FF,&H00141B2E,&H00141B2E,0,0,0,0,100,100,0,0,1,1,0,2,85,85,17,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    for entry in subtitle_entries:
        text="\\N".join(textwrap.wrap(entry["text"],width=105,break_long_words=False,break_on_hyphens=False)).replace("{","").replace("}","")
        style+=f"Dialogue: 0,{ass_time(entry['start'])},{ass_time(entry['end'])},Default,,0,0,0,,{text}\n"
    (target/"captions.ass").write_text(style,encoding="utf-8-sig")
    frames=sorted(({**f,"time":f["time"]*action_scale} for f in recorded["frames"]),key=lambda item:item["time"])
    frame_list=[]
    for frame_index,frame in enumerate(frames):
        next_time=frames[frame_index+1]["time"] if frame_index+1<len(frames) else duration
        interval=max(.001,next_time-frame["time"])
        frame_list += ["file '"+str(Path(frame["path"]).resolve()).replace("\\","/")+"'",f"duration {interval:.6f}"]
    frame_list.append("file '"+str(Path(recorded["reference"]).resolve()).replace("\\","/")+"'")
    (target/"frames.ffconcat").write_text("\n".join(frame_list)+"\n",encoding="utf-8")
    relative=target.relative_to(ROOT).as_posix()
    font=(fonts/"segoeui.ttf").relative_to(ROOT).as_posix()
    bold=(fonts/"segoeuib.ttf").relative_to(ROOT).as_posix()
    vf=(f"fps=30,setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration={duration:.6f},trim=duration={duration:.6f},"
        f"pad=1920:1080:(ow-iw)/2:88:color=0x141b2e,"
        "drawbox=x=0:y=84:w=iw:h=4:color=0xff87d8:t=fill,"
        f"drawtext=fontfile={font}:textfile={relative}/eyebrow.txt:fontsize=14:fontcolor=0xb6bed0:x=45:y=10,"
        f"drawtext=fontfile={bold}:textfile={relative}/title.txt:fontsize=29:fontcolor=white:x=45:y=36,"
        f"drawtext=fontfile={bold}:textfile={relative}/badge.txt:fontsize=15:fontcolor=0xffa4e1:x=w-tw-45:y=33,"
        f"drawtext=fontfile={font}:textfile={relative}/caption.txt:fontsize=19:fontcolor=0xffa4e1:x=(w-tw)/2:y=963,"
        f"subtitles={relative}/captions.ass:fontsdir={fonts.relative_to(ROOT).as_posix()}")
    delay=0 if supplied else 450
    run(["-y","-f","concat","-safe","0","-i",target/"frames.ffconcat","-i",audio["audio"],
         "-filter_complex",f"[0:v]{vf}[v];[1:a]adelay={delay},loudnorm=I=-16:TP=-1.5:LRA=7,aresample=48000,apad,atrim=duration={duration:.6f},afade=t=in:d=0.025,afade=t=out:st={duration-.1:.6f}:d=0.1[a]",
         "-map","[v]","-map","[a]","-c:v","libx264","-preset","veryfast","-crf","20","-pix_fmt","yuv420p","-r","30","-threads","4",
         "-c:a","aac","-b:a","160k","-ac","2","-ar","48000","-t",f"{duration:.6f}","-movflags","+faststart",output],target/"render.log")
    (target/"ready.json").write_text(json.dumps({"duration":duration,"signature":signature}))
    print("RENDER",recorded["key"],f"{duration:.1f}s",flush=True)
    return {"key":recorded["key"],"path":str(output),"duration":duration,"captions":subtitle_entries,"reference":recorded["reference"],"signature":signature}


def joined_recording(keys,index):
    """Keep PCM continuous through scene boundaries; encode AAC only once."""
    path=CACHE/"user-narration"/(digest([index[k]["signature"] for k in keys])+"-master.wav")
    path.parent.mkdir(exist_ok=True)
    if not path.exists():
        with wave.open(str(path),"wb") as destination:
            for number,key in enumerate(keys):
                with wave.open(index[key]["audio"],"rb") as source:
                    if number==0:
                        destination.setparams(source.getparams())
                    destination.writeframes(source.readframes(source.getnframes()))
    return path


def concatenate(paths,output,metadata=None,subtitles=None,master_audio=None,duration=None,clip_durations=None):
    def file_state(path):
        path=Path(path)
        stat=path.stat()
        return {"path":str(path.resolve()),"size":stat.st_size,"mtime_ns":stat.st_mtime_ns}
    signature=digest({"clips":[file_state(p) for p in paths],"durations":clip_durations,
        "audio":file_state(master_audio) if master_audio else None,"duration":duration,
        "metadata":Path(metadata).read_text(encoding="utf-8") if metadata else None,
        "subtitles":Path(subtitles).read_text(encoding="utf-8") if subtitles else None,"version":2 if metadata else 1})
    assembly_cache=CACHE/"assembly"
    assembly_cache.mkdir(exist_ok=True)
    ready=assembly_cache/(digest(str(output.resolve()))+".json")
    if output.exists() and ready.exists():
        saved=json.loads(ready.read_text(encoding="utf-8"))
        if saved=={"signature":signature,"output":file_state(output)}:
            print("ASSEMBLY",output.name,"cached",flush=True)
            return
    manifest=output.with_suffix(".concat.txt")
    rows=[]
    for number,path in enumerate(paths):
        rows.append("file '"+str(Path(path).resolve()).replace("\\","/").replace("'","'\\''")+"'")
        if clip_durations:
            rows.append(f"duration {clip_durations[number]:.9f}")
    manifest.write_text("\n".join(rows),encoding="utf-8")
    args=["-y","-f","concat","-safe","0","-i",manifest]
    next_input=1
    if master_audio:
        args += ["-i",master_audio]
        audio_input=next_input
        next_input+=1
    if subtitles:
        args += ["-i",subtitles]
        subtitle_input=next_input
        next_input+=1
    if metadata:
        args += ["-i",metadata]
        meta_index=next_input
    args += ["-map","0:v:0","-map",f"{audio_input if master_audio else 0}:a:0","-c:v","copy"]
    if master_audio:
        args += ["-af",f"loudnorm=I=-16:TP=-1.5:LRA=7,aresample=48000,apad,atrim=duration={duration:.6f}","-c:a","aac","-b:a","160k","-ac","2","-ar","48000","-t",f"{duration:.6f}"]
    else:
        args += ["-c:a","copy"]
    if subtitles:
        args += ["-map",f"{subtitle_input}:0","-c:s","mov_text","-disposition:s:0","0","-metadata:s:s:0","language=rus","-metadata:s:s:0","title=Русские субтитры"]
    if metadata:
        args += ["-map_metadata",str(meta_index),"-map_chapters",str(meta_index)]
        # Bound chapter sample durations: large automatic movie timescales can overflow.
        args += ["-movie_timescale","1000"]
    args += ["-metadata:s:a:0","language=rus","-movflags","+faststart",output]
    run(args,output.with_suffix(".log"))
    ready.write_text(json.dumps({"signature":signature,"output":file_state(output)},indent=2),encoding="utf-8")


def assemble(script,chapters,output=OUTPUT):
    from video_guide.audio import external_audio
    supplied=external_audio(script) if script["voice"]["engine"]=="external" else None
    output.mkdir(parents=True,exist_ok=True)
    (output/"chapters").mkdir(exist_ok=True)
    (output/"references").mkdir(exist_ok=True)
    timeline=[]
    all_paths=[]
    all_keys=[]
    all_durations=[]
    subtitles=[]
    elapsed=0
    transcript=[]
    for chapter in script["chapters"]:
        if chapter["id"] not in chapters:
            continue
        shots=chapters[chapter["id"]]
        start=elapsed
        chapter_output=output/"chapters"/(chapter["id"]+".mp4")
        keys=[shot["key"] for shot in shots]
        durations=[s["duration"] for s in shots]
        concatenate([shot["path"] for shot in shots],chapter_output,master_audio=joined_recording(keys,supplied) if supplied else None,duration=sum(durations),clip_durations=durations if supplied else None)
        all_keys.extend(keys)
        all_durations.extend(durations)
        for i,shot in enumerate(shots):
            for entry in shot["captions"]:
                subtitles.append({**entry,"start":entry["start"]+elapsed,"end":entry["end"]+elapsed})
            elapsed+=shot["duration"]
            all_paths.append(shot["path"])
            shutil.copyfile(shot["reference"],output/"references"/(shot["key"]+".png"))
        timeline.append({"id":chapter["id"],"title":chapter["title"],"start":start,"end":elapsed,"file":"chapters/"+chapter_output.name})
        transcript.append(chapter["title"]+"\n"+"\n\n".join(shot["text"] for shot in chapter["shots"]))
    srt=output/"GlaDO_subtitles_ru.srt"
    srt.write_text("\n\n".join(f"{i+1}\n{srt_time(entry['start'])} --> {srt_time(entry['end'])}\n{entry['text']}" for i,entry in enumerate(subtitles))+"\n",encoding="utf-8")
    vtt=output/"GlaDO_subtitles_ru.vtt"
    vtt.write_text("WEBVTT\n\n"+"\n\n".join(f"{srt_time(e['start']).replace(',','.')} --> {srt_time(e['end']).replace(',','.')}\n{e['text']}" for e in subtitles)+"\n",encoding="utf-8")
    metadata=output/"chapters.ffmetadata"
    voice_note="Озвучка из аудиофайлов пользователя." if supplied else "Русская озвучка создана локальной нейросетью."
    body=f";FFMETADATA1\ntitle=GlaDO — полная видеоинструкция\nartist=GlaDO\ncomment=Учебный контур. {voice_note}\n"
    for chapter in timeline:
        body+=f"\n[CHAPTER]\nTIMEBASE=1/1000\nSTART={round(chapter['start']*1000)}\nEND={round(chapter['end']*1000)}\ntitle={chapter['title']}\n"
    metadata.write_text(body,encoding="utf-8")
    filename="GlaDO_full_guide_ru.mp4" if len(timeline)==len(script["chapters"]) else "GlaDO_preview_ru.mp4"
    concatenate(all_paths,output/filename,metadata,srt,master_audio=joined_recording(all_keys,supplied) if supplied else None,duration=elapsed,clip_durations=all_durations if supplied else None)
    (output/"timeline.json").write_text(json.dumps({"duration":elapsed,"video":filename,"chapters":timeline},ensure_ascii=False,indent=2),encoding="utf-8")
    (output/"GlaDO_transcript_ru.txt").write_text("\n\n".join(transcript),encoding="utf-8")
    links="".join(f'<button onclick="jump({c["start"]})"><span>{srt_time(c["start"]).split(",")[0]}</span>{html.escape(c["title"])}</button>' for c in timeline)
    page=f'''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>GlaDO · Видеоинструкция</title><style>body{{margin:0;background:#141b2e;color:#eef2fa;font:16px Segoe UI,Arial}}main{{max-width:1450px;margin:40px auto;padding:0 24px}}h1{{font-size:36px}}.tag{{color:#ffa4e1}}video{{width:100%;border-radius:16px;background:#090e1b}}.layout{{display:grid;grid-template-columns:1fr 360px;gap:24px}}nav{{max-height:72vh;overflow:auto}}button{{display:block;background:#1f2941;border:0;color:#fff;text-align:left;width:100%;padding:14px;margin:0 0 7px;border-radius:8px;cursor:pointer}}button span{{display:block;color:#ffa4e1;font-size:12px;margin-bottom:4px}}a{{color:#ffb6e8}}footer{{color:#aeb8ce;padding:22px 0}}@media(max-width:1000px){{.layout{{display:block}}nav{{max-height:none;margin-top:24px}}}}</style><main><div class="tag">GlaDO SYSTEM · УЧЕБНЫЙ КОНТУР</div><h1>Полный рабочий цикл продавца</h1><p>{len(timeline)} глав · {elapsed/60:.0f} минут · русская озвучка · субтитры</p><div class="layout"><section><video id="guide" controls preload="metadata" src="{filename}"></video><p><a href="{filename}">Скачать MP4</a> · <a href="GlaDO_transcript_ru.txt">Текст инструкции</a> · <a href="GlaDO_subtitles_ru.srt">Субтитры SRT</a> · <a href="storyboard.html">Референсы сцен</a></p></section><nav>{links}</nav></div><footer>Все цифры и операции учебные. {voice_note}</footer></main><script>const video=document.getElementById('guide');function jump(time){{video.currentTime=time;video.play()}}const track=document.createElement('track');track.kind='subtitles';track.label='Русский';track.srclang='ru';track.src=URL.createObjectURL(new Blob([{json.dumps(vtt.read_text(encoding="utf-8"),ensure_ascii=False)}],{{type:'text/vtt'}}));video.append(track);</script></html>'''
    (output/"index.html").write_text(page,encoding="utf-8")
    by_id={chapter["id"]:chapter for chapter in script["chapters"]}
    cards="".join(f'<article><h2>{html.escape(c["title"])}</h2><img src="references/{c["id"]}-01.png"><p>{html.escape(by_id[c["id"]]["shots"][0]["caption"])}</p><a href="{c["file"]}">Открыть главу</a></article>' for c in timeline)
    (output/"storyboard.html").write_text('<!doctype html><meta charset="utf-8"><title>GlaDO · Референсы</title><style>body{font:16px Segoe UI;background:#f4f4f9;color:#141b2e;margin:35px}main{display:grid;grid-template-columns:repeat(2,1fr);gap:24px}article{background:white;padding:22px;border-radius:12px}img{width:100%;border:1px solid #ddd}h2{font-size:20px}</style><h1>Референсы и оглавление</h1><p>Кадры настоящего тестового интерфейса. Тексты и сценарии редактируются отдельно.</p><main>'+cards+'</main>',encoding="utf-8")
    print(f"ASSEMBLED {filename}: {elapsed/60:.1f} minutes, {len(timeline)} chapters",flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--chapters",nargs="*")
    parser.add_argument("--watch",action="store_true")
    parser.add_argument("--jobs",type=int,choices=(1,2,3),default=2)
    args=parser.parse_args()
    script=json.loads((ROOT/"video_guide/script.ru.json").read_text(encoding="utf-8"))
    audio=json.loads((CACHE/"audio-index.json").read_text(encoding="utf-8"))
    from video_guide.capture import fingerprint
    completed={}
    selected=[chapter for chapter in script["chapters"] if not args.chapters or chapter["id"] in args.chapters]
    ready={}
    deadline=time.monotonic()+3600
    while True:
        for chapter in selected:
            signature=fingerprint(chapter)
            path=CACHE/"captures"/(chapter["id"]+"-"+signature)/"capture.json"
            if not path.exists():
                continue
            captured=json.loads(path.read_text(encoding="utf-8"))
            stamp=digest(captured)
            if ready.get(chapter["id"])==stamp:
                continue
            with ThreadPoolExecutor(max_workers=args.jobs) as executor:
                futures=[executor.submit(render_shot,chapter,shot,index,captured,audio[chapter["id"]+f"-{index+1:02}"]) for index,shot in enumerate(chapter["shots"])]
                completed[chapter["id"]]=[future.result() for future in futures]
            ready[chapter["id"]]=stamp
            (CACHE/"render-index.json").write_text(json.dumps(completed,ensure_ascii=False,indent=2),encoding="utf-8")
        if not args.watch or len(completed)==len(selected):
            break
        if time.monotonic()>deadline:
            raise RuntimeError("Capture wait exceeded one hour; inspect capture-failures.json")
        time.sleep(3)
    (CACHE/"render-index.json").write_text(json.dumps(completed,ensure_ascii=False,indent=2),encoding="utf-8")
    assemble(script,completed)


if __name__ == "__main__":
    main()
