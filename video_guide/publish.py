"""Copy a verified video release into the frontend's deployable public assets."""

import hashlib
import json
import shutil
from pathlib import Path

from video_guide.render import OUTPUT, run, srt_time
from video_guide.runtime import ROOT


def sha(path):
    hasher=hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda:source.read(1024*1024),b""):
            hasher.update(block)
    return hasher.hexdigest()


def main():
    report=json.loads((OUTPUT/"quality-report.json").read_text(encoding="utf-8"))
    timeline=json.loads((OUTPUT/"timeline.json").read_text(encoding="utf-8"))
    movie=OUTPUT/timeline["video"]
    signature=sha(movie)
    if report["status"]!="passed" or signature!=report["video_sha256"]:
        raise RuntimeError("Run python -m video_guide.quality for this MP4 before publishing")
    frontend=ROOT.parent/"glado-frontend"
    assets=frontend/"public/videos"
    assets.mkdir(parents=True,exist_ok=True)
    stem="glado-guide-ru-"+signature[:12]
    destination=assets/(stem+".mp4")
    if not destination.exists() or sha(destination)!=signature:
        temporary=destination.with_suffix(".mp4.tmp")
        shutil.copyfile(movie,temporary)
        if sha(temporary)!=signature:
            raise RuntimeError("Published video checksum mismatch")
        temporary.replace(destination)
    poster=assets/(stem+".jpg")
    if not poster.exists():
        run(["-y","-ss","12","-i",movie,"-frames:v","1","-vf","scale=1280:-2","-q:v","3",poster],OUTPUT/"landing-poster.log")
    transcript=assets/(stem+".txt")
    shutil.copyfile(OUTPUT/"GlaDO_transcript_ru.txt",transcript)
    chapters=assets/(stem+"-chapters.vtt")
    chapters.write_text("WEBVTT\n\n"+"\n\n".join(
        f"{srt_time(c['start']).replace(',','.')} --> {srt_time(c['end']).replace(',','.')}\n{c['title']}"
        for c in timeline["chapters"])+"\n",encoding="utf-8")
    metadata={
        "src":"/videos/"+destination.name,"poster":"/videos/"+poster.name,
        "transcript":"/videos/"+transcript.name,"chaptersTrack":"/videos/"+chapters.name,
        "durationSeconds":timeline["duration"],"chapters":len(timeline["chapters"]),
        "language":"ru","sha256":signature,"sizeBytes":destination.stat().st_size,
    }
    (frontend/"src/data/video-guide.json").write_text(json.dumps(metadata,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(f"LANDING VIDEO: {destination.name}, {metadata['chapters']} chapters, {metadata['durationSeconds']/60:.1f} minutes")


if __name__=="__main__":
    main()
