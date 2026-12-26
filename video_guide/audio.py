"""Local neural narration with sentence-level caching and exact subtitle times."""

import argparse
import hashlib
import json
import re
import shutil
import time
import wave
from pathlib import Path

from video_guide.runtime import CACHE, ROOT


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()[:24]


def duration(path):
    with wave.open(str(path),"rb") as audio:
        return audio.getnframes()/audio.getframerate()


def sentences(text):
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+",text.strip()) if part.strip()]


def voice_path():
    local=CACHE/"models/ru_RU-dmitri-medium.onnx"
    return local if local.exists() else ROOT.parent/".audit-tools/video-guide/ru_RU-dmitri-medium.onnx"


def external_audio(script,strict=True):
    """Resolve portable supplied recordings; changed text requires a new recording."""
    manifest_path=(ROOT/script["voice"]["manifest"]).resolve()
    manifest=json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {"scenes":{}}
    index={}
    for chapter in script["chapters"]:
        for number,shot in enumerate(chapter["shots"],1):
            key=chapter["id"]+f"-{number:02}"
            entry=manifest["scenes"].get(key)
            valid=entry is not None and entry["text_hash"]==digest(shot["text"])
            if valid:
                entry={**entry,"audio":str(manifest_path.parent/entry["audio"]),"timing":str(manifest_path.parent/entry["timing"])}
                valid=Path(entry["audio"]).is_file() and Path(entry["timing"]).is_file()
                if valid:
                    valid=all(hashlib.sha256(Path(entry[k]).read_bytes()).hexdigest()==entry[k+"_sha256"] for k in ("audio","timing") if k+"_sha256" in entry)
            if not valid:
                if strict:
                    raise ValueError(f"Recording missing or narration changed: {key}. Import the updated WAV and its matching script before rendering.")
                entry={"signature":digest({"missing_recording":key,"text":shot["text"]}),"missing":True}
            index[key]=entry
    return index


def build_audio(script,selected=None):
    if script["voice"]["engine"]=="external":
        index=external_audio(script)
        target=CACHE/"audio"
        target.mkdir(parents=True,exist_ok=True)
        for entry in index.values():
            shutil.copyfile(entry["timing"],target/(entry["signature"]+".json"))
        (CACHE/"audio-index.json").write_text(json.dumps(index,ensure_ascii=False,indent=2),encoding="utf-8")
        print(f"VOICE: {len(index)} supplied recordings, no synthesis",flush=True)
        return index
    from piper_tts import PiperVoice, SynthesisConfig
    target=CACHE/"audio"
    target.mkdir(parents=True,exist_ok=True)
    model=voice_path()
    if not model.is_file():
        raise RuntimeError("Run python -m video_guide.bootstrap to download the pinned local voice")
    voice=None
    profile=script["voice"]
    config=SynthesisConfig(length_scale=profile["length_scale"],noise_scale=profile["noise_scale"],noise_w_scale=profile["noise_w_scale"])
    model_hash=hashlib.sha256(model.read_bytes()).hexdigest()
    index_path=CACHE/"audio-index.json"
    index=json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    total=0
    processed=0
    for chapter in script["chapters"]:
        if selected and chapter["id"] not in selected:
            continue
        for number,shot in enumerate(chapter["shots"]):
            key=chapter["id"]+f"-{number+1:02}"
            signature=digest({"text":shot["text"],"profile":profile,"model":model_hash,"silence":.14})
            destination=target/(signature+".wav")
            timing_file=target/(signature+".json")
            if not destination.exists() or not timing_file.exists():
                clips=[]
                for sentence in sentences(shot["text"]):
                    sentence_hash=digest({"text":sentence,"profile":profile,"model":model_hash})
                    sentence_path=target/("sentence-"+sentence_hash+".wav")
                    if not sentence_path.exists():
                        if voice is None:
                            voice=PiperVoice.load(model)
                        with wave.open(str(sentence_path),"wb") as handle:
                            voice.synthesize_wav(sentence,handle,syn_config=config)
                    clips.append((sentence,sentence_path))
                elapsed=0
                timings=[]
                with wave.open(str(destination),"wb") as result:
                    with wave.open(str(clips[0][1]),"rb") as first:
                        result.setparams(first.getparams())
                    for sentence,path in clips:
                        with wave.open(str(path),"rb") as source:
                            params=source.getparams()
                            length=source.getnframes()/source.getframerate()
                            result.writeframes(source.readframes(source.getnframes()))
                        timings.append({"start":round(elapsed,4),"end":round(elapsed+length,4),"text":sentence})
                        gap=.14
                        result.writeframes(b"\x00"*int(params.framerate*gap)*params.sampwidth*params.nchannels)
                        elapsed+=length+gap
                timing_file.write_text(json.dumps({"duration":duration(destination),"sentences":timings,"engine":"piper-tts-1.9.0","voice":"ru_RU-dmitri-medium","text":shot["text"],"model_sha256":model_hash},ensure_ascii=False,indent=2),encoding="utf-8")
                status="synthesized"
            else:
                status="cached"
            data=json.loads(timing_file.read_text(encoding="utf-8"))
            index[key]={"signature":signature,"audio":str(destination),"timing":str(timing_file),"duration":data["duration"]}
            total+=data["duration"]
            processed+=1
            print(f"VOICE {key} {status} {data['duration']:.1f}s",flush=True)
    (CACHE/"audio-index.json").write_text(json.dumps(index,ensure_ascii=False,indent=2),encoding="utf-8")
    print(f"VOICE COMPLETE {processed} shots, {total/60:.1f} minutes",flush=True)
    return index


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--chapters",nargs="*")
    args=parser.parse_args()
    script=json.loads((ROOT/"video_guide/script.ru.json").read_text(encoding="utf-8"))
    print("Narration words:",sum(len(shot['text'].split()) for c in script['chapters'] for shot in c['shots']),flush=True)
    build_audio(script,args.chapters)
