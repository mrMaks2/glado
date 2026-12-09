"""Validate the delivered film, subtitles and every recorded application chapter."""

import hashlib
import json
import re
import struct
import subprocess
import wave
from datetime import datetime, timezone
from pathlib import Path

from video_guide.capture import fingerprint
from video_guide.render import FFMPEG, OUTPUT
from video_guide.runtime import CACHE, ROOT


def check_supplied_narration(script,timeline):
    from video_guide.audio import external_audio
    from video_guide.render import joined_recording
    index=external_audio(script)
    manifest_path=(ROOT/script["voice"]["manifest"]).resolve()
    manifest=json.loads(manifest_path.read_text(encoding="utf-8"))
    assert all(p["word_coverage"]>=.88 for p in manifest["coverage"])
    source_pcm=[]
    for source in manifest["sources"]:
        path=manifest_path.parent/source.get("file",f"audio{source['part']}.wav")
        assert hashlib.sha256(path.read_bytes()).hexdigest()==source["sha256"]
        with wave.open(str(path),"rb") as handle:
            rate=handle.getframerate();width=handle.getsampwidth()*handle.getnchannels()
            assert abs(handle.getnframes()/rate-source["duration"])<.0001
            source_pcm.append(handle.readframes(handle.getnframes()))
    original=b"".join(source_pcm);expected=bytearray();last=0
    for edit in manifest["edits"]:
        start=round(edit["start"]*rate);end=round(edit["end"]*rate)
        expected.extend(original[last*width:start*width]);last=end
    expected.extend(original[last*width:])
    keys=[chapter["id"]+f"-{n+1:02}" for chapter in script["chapters"] for n in range(len(chapter["shots"]))]
    full_size=round(manifest["duration"]*rate)*width
    edited=bytes(expected[:full_size])+b"\0"*max(0,full_size-len(expected))
    ranges={};position=0
    for key,entry in manifest["scenes"].items():
        length=round(entry["duration"]*rate)*width
        ranges[key]=(position,position+length);position+=length
    expected=b"".join(edited[slice(*ranges[key])] for key in keys)
    with wave.open(str(joined_recording(keys,index)),"rb") as handle:
        duration=handle.getnframes()/handle.getframerate()
        actual=handle.readframes(handle.getnframes())
    expected=bytes(expected[:len(actual)])+b"\0"*max(0,len(actual)-len(expected))
    assert actual==expected,"PCM changed or a gap/duplicate was introduced at a scene boundary"
    assert abs(duration-timeline["duration"])<.0001
    assert abs(duration-sum(index[key]["duration"] for key in keys))<.0001
    return {"source_wav_parts":len(source_pcm),"scenes":len(keys),"word_coverage":manifest["coverage"],
            "continuous_pcm_matches_sources":True,"mp3_duplicates_used":False,"editorial_cuts":manifest["edits"],
            "duration_seconds":duration,"paid_api_calls":0}


def check_scene_sync(script,movie):
    """Verify video timestamps after stream-copy concatenation against source clips."""
    rendered=json.loads((CACHE/"render-index.json").read_text(encoding="utf-8"))
    rows=[];elapsed=0
    for chapter in script["chapters"]:
        for scene in rendered[chapter["id"]]:
            rows.append((elapsed,scene));elapsed+=scene["duration"]
    form_scenes={"07-costs-02","09-finance-import-02","11-strategy-02","22-purchase-plan-01","22-purchase-plan-03"}
    selected=sorted({0,len(rows)//3,len(rows)//2,len(rows)*2//3,len(rows)-4,len(rows)-1} |
                    {number for number,(_,scene) in enumerate(rows) if scene["key"] in form_scenes})
    def frame_hash(path,seconds):
        output=subprocess.run([FFMPEG,"-nostdin","-v","error","-ss",f"{seconds:.6f}","-i",str(path),"-map","0:v:0","-frames:v","1","-f","framemd5","-"],capture_output=True,text=True,check=True).stdout
        return [r for r in output.splitlines() if not r.startswith("#")][-1].split(",")[-1].strip()
    checked=[]
    for number in selected:
        start,scene=rows[number]
        local=scene["duration"]-2 if scene["key"] in form_scenes else min(8,scene["duration"]/2)
        expected=frame_hash(scene["path"],local)
        actual=frame_hash(movie,start+local)
        assert actual==expected,(scene["key"],"Video drift or frame mismatch",start+local)
        checked.append({"scene":scene["key"],"time":start+local,"decoded_frame_matches_source":True})
    return checked


def check_player(timeline):
    from playwright.sync_api import sync_playwright
    from video_guide.capture import CHROME
    errors=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=CHROME,headless=True)
        page=browser.new_page(viewport={"width":1600,"height":1080})
        page.on("pageerror",lambda error:errors.append(str(error)))
        page.goto((OUTPUT/"index.html").as_uri())
        page.wait_for_function("document.querySelector('video').readyState >= 1",timeout=30000)
        assert page.locator("nav button").count()==len(timeline["chapters"])
        page.locator("nav button").nth(14).click()
        expected=timeline["chapters"][14]["start"]
        page.wait_for_function("expected => {const v=document.querySelector('video');return !v.seeking && v.readyState>=2 && Math.abs(v.currentTime-expected)<3}",arg=expected)
        page.wait_for_timeout(300)
        page.locator("video").evaluate("v=>v.pause()")
        assert page.locator("video track").count()==1
        page.screenshot(path=str(OUTPUT/"player-preview.png"),full_page=True)
        browser.close()
    assert not errors,errors
    return {"local_file_playback":True,"chapter_buttons":len(timeline["chapters"]),"seek":True,"vtt_blob_track":True,"javascript_errors":0}


def atoms(path):
    result=[]
    with path.open("rb") as handle:
        while raw:=handle.read(8):
            length,kind=struct.unpack(">I4s",raw)
            header=8
            if length==1:
                length=struct.unpack(">Q",handle.read(8))[0];header=16
            result.append(kind.decode("ascii",errors="replace"))
            if length==0:break
            handle.seek(length-header,1)
    return result


def main():
    script=json.loads((ROOT/"video_guide/script.ru.json").read_text(encoding="utf-8"))
    recipes=json.loads((ROOT/"video_guide/recipes.json").read_text(encoding="utf-8"))
    timeline=json.loads((OUTPUT/"timeline.json").read_text(encoding="utf-8"))
    movie=OUTPUT/"GlaDO_full_guide_ru.mp4"
    report={"created_at":datetime.now(timezone.utc).isoformat(),"status":"running","checks":{}}
    try:
        chapter_count=len(script["chapters"])
        assert len(timeline["chapters"])==chapter_count
        assert not {"28-operator","29-monitoring"}.intersection(c["id"] for c in timeline["chapters"])
        assert not list((OUTPUT/"chapters").glob("28-operator*"))
        assert not list((OUTPUT/"chapters").glob("29-monitoring*"))
        refs=json.loads((OUTPUT/"reference-index.json").read_text(encoding="utf-8"))
        assert sum(len(c["shots"]) for c in refs["chapters"])==sum(len(c["shots"]) for c in script["chapters"])
        shots=0;bad_logs=[]
        for chapter in script["chapters"]:
            folder=CACHE/"captures"/(chapter["id"]+"-"+fingerprint(chapter))
            capture=json.loads((folder/"capture.json").read_text(encoding="utf-8"))
            assert not capture["errors"],capture["errors"]
            assert len(capture["shots"])==len(chapter["shots"])
            for shot in capture["shots"]:
                expected=recipes.get(chapter["id"],{}).get("views",{}).get(shot["view"],{}).get("actions",[])
                assert shot["actions"]==expected,(shot["key"],"Recorded actions do not match current recipe")
            shots+=len(capture["shots"])
            log=folder/"runtime/backend.log"
            if log.exists():
                for line in log.read_text(encoding="utf-8",errors="replace").splitlines():
                    if re.search(r'HTTP/1\.[01]" 5\d\d',line) or "Traceback (most recent call last)" in line:
                        bad_logs.append({"chapter":chapter["id"],"line":line})
        assert not bad_logs,bad_logs
        report["checks"]["recording"]={"chapters":chapter_count,"shots":shots,"application_javascript_errors":0,"application_backend_5xx_or_tracebacks":0,"audience":"seller","technical_chapters_excluded":True,"recipe_actions_verified":True}
        if script["voice"]["engine"]=="external":
            report["checks"]["supplied_narration"]=check_supplied_narration(script,timeline)
        evidence_file=CACHE/"functional-evidence.json"
        if evidence_file.exists():
            evidence=json.loads(evidence_file.read_text(encoding="utf-8"))
            assert evidence["13-repricer"]["upload_status"]=="applied"
            assert evidence["13-repricer"]["automation_runs"]["applied"]>evidence["13-repricer"]["baseline_applied"]
            assert not evidence["13-repricer"]["automation_runs"].get("error",0)
            report["checks"]["functional_samples"]=evidence
            (OUTPUT/"functional-evidence.json").write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding="utf-8")
        probe=subprocess.run([FFMPEG,"-hide_banner","-i",str(movie)],capture_output=True,text=True,encoding="utf-8",errors="replace").stderr
        (OUTPUT/"media-info.txt").write_text(probe,encoding="utf-8")
        assert "Referenced QT chapter track not found" not in probe,"Broken MP4 chapter track"
        for required in ("1920x1080","30 fps","Video: h264","Audio: aac","48000 Hz","(rus)","mov_text"):
            assert required in probe,required
        assert len(re.findall(r"Chapter #0:\d+:",probe))==chapter_count
        match=re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)",probe)
        duration=int(match[1])*3600+int(match[2])*60+float(match[3])
        assert abs(duration-timeline["duration"])<.25,(duration,timeline["duration"])
        layout=atoms(movie)
        assert layout.index("moov")<layout.index("mdat"),layout
        report["checks"]["format"]={"duration_seconds":duration,"size_bytes":movie.stat().st_size,"chapter_markers":chapter_count,"faststart":True,"resolution":"1920x1080","fps":30,"video":"h264","audio":"aac stereo 48000 Hz rus","subtitles":"burned + optional mov_text rus"}
        if script["voice"]["engine"]=="external":
            report["checks"]["scene_synchronization"]=check_scene_sync(script,movie)
        srt=(OUTPUT/"GlaDO_subtitles_ru.srt").read_text(encoding="utf-8")
        entries=re.findall(r"(\d{2}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2}):(\d{2}):(\d{2}),(\d{3})",srt)
        assert len(entries)>250,len(entries)
        previous=0
        for entry in entries:
            h,m,s,ms,H,M,S,MS=map(int,entry)
            start=h*3600+m*60+s+ms/1000;end=H*3600+M*60+S+MS/1000
            assert previous<=start<end<=duration,(previous,start,end,duration)
            previous=end
        report["checks"]["captions"]={"entries":len(entries),"ordered":True,"within_video":True}
        print("QA: decoding complete film",flush=True)
        with (OUTPUT/"decode-check.log").open("w",encoding="utf-8") as log:
            subprocess.run([FFMPEG,"-hide_banner","-nostdin","-v","error","-xerror","-threads","4","-i",str(movie),"-map","0:v:0","-map","0:a:0","-f","null","-"],stdout=log,stderr=subprocess.STDOUT,check=True)
        assert not (OUTPUT/"decode-check.log").read_text(encoding="utf-8").strip(),"Decoder reported an error"
        report["checks"]["full_decode"]="passed"
        print("QA: measuring narration loudness",flush=True)
        measured=subprocess.run([FFMPEG,"-hide_banner","-nostdin","-nostats","-i",str(movie),"-vn","-af","loudnorm=I=-16:TP=-1.5:LRA=7:print_format=json","-f","null","-"],capture_output=True,text=True,encoding="utf-8",errors="replace",check=True).stderr
        (OUTPUT/"loudness-check.log").write_text(measured,encoding="utf-8")
        loudness=json.loads(measured[measured.rfind('{'):measured.rfind('}')+1])
        assert -18<float(loudness["input_i"])<-14,loudness
        assert float(loudness["input_tp"])<-.2,loudness
        report["checks"]["narration_loudness"]={k:loudness[k] for k in ("input_i","input_tp","input_lra")}
        report["checks"]["offline_player"]=check_player(timeline)
        report["video_sha256"]=hashlib.sha256(movie.read_bytes()).hexdigest()
        report["status"]="passed"
        print(f"QA PASS: {chapter_count} chapters / {shots} scenes / {duration/60:.1f} minutes",flush=True)
    except Exception as error:
        report["status"]="failed";report["error"]=str(error)
        raise
    finally:
        (OUTPUT/"quality-report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


if __name__=="__main__":
    main()
