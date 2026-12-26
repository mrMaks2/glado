"""Export durable references and exercise incremental editing against real caches."""

import argparse
import copy
import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from video_guide.audio import digest
from video_guide.capture import fingerprint
from video_guide.dependencies import backend_sources, remember, stale
from video_guide.render import OUTPUT, render_signature
from video_guide.runtime import CACHE, ROOT


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def changes(script):
    from scripts.build_video_guide import plan
    rows=plan(script)
    return {"capture":[r["id"] for r in rows if r["capture_needed"]],
            "voice":[s["key"] for r in rows for s in r["shots"] if s["voice_needed"]],
            "render":[s["key"] for r in rows for s in r["shots"] if s["render_needed"]]}


def verify_incremental(script):
    baseline=changes(script)
    assert baseline=={"capture":[],"voice":[],"render":[]}, baseline
    checks={"unchanged":baseline}
    first_key=script["chapters"][0]["id"]+"-01"
    text=copy.deepcopy(script)
    text["chapters"][0]["shots"][0]["text"]+=" Проверка точечного обновления содержания инструкции."
    result=changes(text)
    assert result=={"capture":[],"voice":[first_key],"render":[first_key]},result
    checks["one_narration_edit"]=result
    caption=copy.deepcopy(script)
    caption["chapters"][0]["shots"][0]["caption"]+=" · новая редакция"
    result=changes(caption)
    assert result=={"capture":[],"voice":[],"render":[first_key]},result
    checks["one_caption_edit"]=result
    # A backend change must force only the mapped chapter and retain its voice.
    from video_guide.dependencies import stale
    target=next((c for c in script["chapters"] if c["id"]=="19-content"),script["chapters"][0])
    with patch("video_guide.dependencies.stale",side_effect=lambda c:c["id"]==target["id"] or stale(c)):
        result=changes(script)
    assert result=={"capture":[target["id"]],"voice":[],"render":[target["id"]+f"-{i+1:02}" for i in range(len(target["shots"]))]},result
    checks["mapped_backend_change"]=result
    c=script["chapters"][0]
    capture=json.loads((CACHE/"captures"/(c["id"]+"-"+fingerprint(c))/"capture.json").read_text(encoding="utf-8"))
    audio=json.loads((CACHE/"audio-index.json").read_text(encoding="utf-8"))[first_key]
    updated=copy.deepcopy(capture)
    updated["shots"][0]["frames"][0]["time"]+=.04
    assert render_signature(c,c["shots"][0],capture,audio["signature"])!=render_signature(c,c["shots"][0],updated,audio["signature"])
    checks["forced_recapture_invalidates_encoding"]=True
    if len(script["chapters"])>1:
        fewer=copy.deepcopy(script)
        fewer["chapters"]=fewer["chapters"][:-1]
        result=changes(fewer)
        assert result=={"capture":[],"voice":[],"render":[]},result
        checks["chapter_removal_needs_only_assembly"]=result
    return checks


def export(script):
    source_refs=ROOT/"video_guide/references"
    source_refs.mkdir(exist_ok=True)
    audio=json.loads((CACHE/"audio-index.json").read_text(encoding="utf-8"))
    release={"created_at":datetime.now(timezone.utc).isoformat(),"schema_version":1,
             "format":"1920x1080 / 30 fps / H.264 / AAC / ru-RU",
             "reference_paths_relative_to":"GlaDO_video_guide",
             "voice":script["voice"],"paid_api_calls":0,"chapters":[]}
    baseline={}
    for chapter in script["chapters"]:
        assert not stale(chapter),"Recapture changed backend before exporting references: "+chapter["id"]
        signature=fingerprint(chapter)
        directory=CACHE/"captures"/(chapter["id"]+"-"+signature)
        captured=json.loads((directory/"capture.json").read_text(encoding="utf-8"))
        assert not captured["errors"],captured["errors"]
        assert len(captured["shots"])==len(chapter["shots"]),chapter["id"]
        backend=backend_sources(chapter)
        assert "MISSING" not in backend.values(),{p:v for p,v in backend.items() if v=="MISSING"}
        sources={}
        for relative in chapter.get("source",[]):
            path=(ROOT.parent/"glado-frontend"/relative).resolve()
            sources[path.relative_to(ROOT.parent).as_posix()]=sha(path)
        sources.update({"glado/"+p:v for p,v in backend.items()})
        item={"id":chapter["id"],"title":chapter["title"],"route":chapter["route"],
              "repository_reference":"video_guide/references/"+chapter["id"]+".png",
              "capture_signature":signature,"source_sha256":sources,"shots":[]}
        for index,(shot,recorded) in enumerate(zip(chapter["shots"],captured["shots"])):
            key=chapter["id"]+f"-{index+1:02}"
            reference=Path(recorded["reference"])
            assert reference.is_file(),reference
            item["shots"].append({"key":key,"view":shot["view"],"caption":shot["caption"],"narration":shot["text"],
                                  "reference":"references/"+key+".png","reference_sha256":sha(reference),
                                  "voice_signature":audio[key]["signature"],"actions":recorded["actions"],"visible_controls":recorded["controls"]})
        shutil.copyfile(captured["shots"][0]["reference"],source_refs/(chapter["id"]+".png"))
        remember(chapter)
        baseline[chapter["id"]]=digest(backend)
        release["chapters"].append(item)
    (source_refs/"source-baseline.json").write_text(json.dumps(baseline,indent=2)+"\n",encoding="utf-8")
    for destination in (source_refs/"reference-index.json",OUTPUT/"reference-index.json"):
        destination.write_text(json.dumps(release,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    # Include editable small sources with the delivered film; models/cache remain local.
    editable=OUTPUT/"editable-sources"
    editable.mkdir(exist_ok=True)
    for name in ("script.ru.json","recipes.json","source-map.json","voice-assets.json","README.txt"):
        shutil.copyfile(ROOT/"video_guide"/name,editable/name)
    shutil.copyfile(ROOT/"video_guide/DELIVERY.txt",OUTPUT/"README.txt")
    from video_guide.voiceover_text import export_text
    export_text(script)
    print(f"REFERENCES: {len(release['chapters'])} chapters, {sum(len(c['shots']) for c in release['chapters'])} scenes",flush=True)
    return release


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--export",action="store_true")
    parser.add_argument("--verify",action="store_true")
    args=parser.parse_args()
    script=json.loads((ROOT/"video_guide/script.ru.json").read_text(encoding="utf-8"))
    if args.export:
        export(script)
    if args.verify:
        result=verify_incremental(script)
        (OUTPUT/"incremental-checks.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
        print("INCREMENTAL CHECKS PASS: unchanged / narration / caption / backend / recapture")


if __name__=="__main__":
    main()
