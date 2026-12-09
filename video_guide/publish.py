"""Copy a verified video release into the frontend's deployable public assets."""

import hashlib
import argparse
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
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--welcome",action="store_true",help="Publish the verified 3–5 minute welcome alongside the full guide")
    args=parser.parse_args()
    output=ROOT.parent/"GlaDO_welcome_video" if args.welcome else OUTPUT
    report=json.loads((output/"quality-report.json").read_text(encoding="utf-8"))
    timeline=json.loads((output/"timeline.json").read_text(encoding="utf-8"))
    movie=output/timeline["video"]
    signature=sha(movie)
    if report["status"]!="passed" or signature!=report["video_sha256"]:
        raise RuntimeError("Run python -m video_guide.quality for this MP4 before publishing")
    frontend=ROOT.parent/"glado-frontend"
    assets=frontend/"public/videos"
    assets.mkdir(parents=True,exist_ok=True)
    stem=("glado-welcome-ru-" if args.welcome else "glado-guide-ru-")+signature[:12]
    destination=assets/(stem+".mp4")
    if not destination.exists() or sha(destination)!=signature:
        temporary=destination.with_suffix(".mp4.tmp")
        shutil.copyfile(movie,temporary)
        if sha(temporary)!=signature:
            raise RuntimeError("Published video checksum mismatch")
        temporary.replace(destination)
    poster=assets/(stem+".jpg")
    if not poster.exists():
        run(["-y","-ss","4" if args.welcome else "12","-i",movie,"-frames:v","1","-vf","scale=1280:-2","-q:v","3",poster],output/"landing-poster.log")
    transcript=assets/(stem+".txt")
    shutil.copyfile(output/("GlaDO_welcome_voiceover_ru.txt" if args.welcome else "GlaDO_transcript_ru.txt"),transcript)
    chapters=assets/(stem+"-chapters.vtt")
    chapters.write_text("WEBVTT\n\n"+"\n\n".join(
        f"{srt_time(c['start']).replace(',','.')} --> {srt_time(c['end']).replace(',','.')}\n{c['title']}"
        for c in timeline["scenes" if args.welcome else "chapters"])+"\n",encoding="utf-8")
    metadata={
        "src":"/videos/"+destination.name,"poster":"/videos/"+poster.name,
        "transcript":"/videos/"+transcript.name,"chaptersTrack":"/videos/"+chapters.name,
        "durationSeconds":round(timeline["duration"],3),"chapters":len(timeline["scenes" if args.welcome else "chapters"]),
        "language":"ru","sha256":signature,"sizeBytes":destination.stat().st_size,
        "kind":"welcome" if args.welcome else "full-guide",
    }
    manifest="welcome-video.json" if args.welcome else "video-guide.json"
    (frontend/"src/data"/manifest).write_text(json.dumps(metadata,ensure_ascii=False,indent=2)+"\n",encoding="utf-8",newline="\n")
    print(f"LANDING VIDEO: {destination.name}, {metadata['chapters']} chapters, {metadata['durationSeconds']/60:.1f} minutes")


if __name__=="__main__":
    main()
