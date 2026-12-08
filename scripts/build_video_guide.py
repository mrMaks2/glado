"""Build/update the Russian guide from real sandbox UI, without paid APIs.

--plan explains exactly which chapters need recapture, new voice, or encoding.
Only changed assets are rebuilt; the final film is concatenated without re-encoding.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))


def plan(script):
    from video_guide.audio import digest,voice_path,external_audio
    from video_guide.capture import fingerprint
    from video_guide.render import render_signature
    from video_guide.dependencies import stale
    from video_guide.runtime import CACHE
    supplied=external_audio(script,strict=False) if script["voice"]["engine"]=="external" else None
    model_hash=None
    if supplied is None:
        model=voice_path()
        if model.exists():
            model_hash=hashlib.sha256(model.read_bytes()).hexdigest()
        else:
            model_hash=json.loads((ROOT/"video_guide/voice-assets.json").read_text())["voices"]["dmitri"]["ru_RU-dmitri-medium.onnx"]["sha256"]
    result=[]
    for chapter in script["chapters"]:
        capture_signature=fingerprint(chapter)
        capture_path=CACHE/"captures"/(chapter["id"]+"-"+capture_signature)/"capture.json"
        capture_needed=not capture_path.exists() or stale(chapter)
        capture=json.loads(capture_path.read_text(encoding="utf-8")) if not capture_needed else None
        shots=[]
        for index,shot in enumerate(chapter["shots"]):
            key=chapter["id"]+f"-{index+1:02}"
            audio_signature=supplied[key]["signature"] if supplied is not None else digest({"text":shot["text"],"profile":script["voice"],"model":model_hash,"silence":.14})
            voice_needed=(supplied[key].get("missing",False) if supplied is not None else False) or not (CACHE/"audio"/(audio_signature+".json")).exists()
            signature=render_signature(chapter,shot,capture,audio_signature) if capture else "uncaptured"
            render_needed=capture_needed or voice_needed or not (CACHE/"render"/signature/"ready.json").exists()
            shots.append({"key":chapter["id"]+f"-{index+1:02}","voice_needed":voice_needed,"render_needed":render_needed})
        result.append({"id":chapter["id"],"title":chapter["title"],"capture_needed":capture_needed,"shots":shots})
    return result


def build(args):
    from video_guide.runtime import CACHE, stack
    CACHE.mkdir(exist_ok=True)
    script=json.loads((ROOT/"video_guide/script.ru.json").read_text(encoding="utf-8"))
    state=plan(script)
    if args.chapters:
        unknown=set(args.chapters)-{c["id"] for c in script["chapters"]}
        if unknown:
            raise ValueError("Unknown chapter IDs: "+", ".join(sorted(unknown)))
    if args.plan:
        for chapter in state:
            voices=sum(shot["voice_needed"] for shot in chapter["shots"])
            renders=sum(shot["render_needed"] for shot in chapter["shots"])
            print(f"{chapter['id']}: capture={'YES' if chapter['capture_needed'] else 'cached'}, voice={voices}, render={renders} — {chapter['title']}")
        print("No paid API calls. Unchanged voice sentences and completed clips are reused.")
        return
    from video_guide.bootstrap import main as bootstrap
    from video_guide.audio import build_audio
    if script["voice"]["engine"]!="external":
        bootstrap()
    # Also rebuild the index from cached WAVs when a sentence has been reused.
    build_audio(script)
    selected=[chapter["id"] for chapter in state if (chapter["capture_needed"] or args.refresh_capture) and (not args.chapters or chapter["id"] in args.chapters)]
    if selected:
        normal=[chapter for chapter in selected if chapter!="29-monitoring"]
        if normal:
            base_hash=hashlib.sha256((ROOT/"video_guide/seed.py").read_bytes()+(ROOT/"video_guide/runtime.py").read_bytes()).hexdigest()[:16]
            base=CACHE/"bases"/base_hash
            if not (base/"context.json").exists():
                # A failed previous initialization must never be treated as a baseline.
                if base.exists() and any(base.iterdir()):
                    base=base.with_name(base.name+"-retry-"+str(time.time_ns()))
                with stack(base,initialize=True,frontend=False):
                    pass
            command=[sys.executable,"-u","-m","video_guide.capture","--base",str(base),"--chapters",*normal]
            if args.refresh_capture:
                command.append("--force")
            subprocess.run(command,cwd=ROOT,check=True)
        if "29-monitoring" in selected:
            stop=CACHE/"monitoring-stop"
            for path in (stop,stop.with_suffix(".json")):
                if path.exists():path.unlink()
            log=(CACHE/"monitoring-recording.log").open("w",encoding="utf-8")
            process=subprocess.Popen([sys.executable,"-u","scripts/smoke_monitoring.py","--pause-for-capture",str(stop)],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
            try:
                command=[sys.executable,"-u","-m","video_guide.observability"]
                if args.refresh_capture:
                    command.append("--force")
                subprocess.run(command,cwd=ROOT,check=True)
            finally:
                stop.write_text("Recording complete\n")
                process.wait(timeout=120)
                log.close()
    subprocess.run([sys.executable,"-u","-m","video_guide.render"],cwd=ROOT,check=True)
    final_state=plan(script)
    if any(c["capture_needed"] or any(s["voice_needed"] or s["render_needed"] for s in c["shots"]) for c in final_state):
        raise RuntimeError("Selected chapters built; other chapters are stale. Run without --chapters to finish the complete film.")
    subprocess.run([sys.executable,"-u","-m","video_guide.maintenance","--export"],cwd=ROOT,check=True)
    print("Guide built. Open ../GlaDO_video_guide/index.html")


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan",action="store_true")
    parser.add_argument("--chapters",nargs="*")
    parser.add_argument("--refresh-capture",action="store_true")
    build(parser.parse_args())
