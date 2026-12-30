"""Import user narration and align its words to the editable seller script."""

import argparse
import bisect
import difflib
import hashlib
import json
import re
import shutil
import subprocess
import time
import textwrap
import wave
from pathlib import Path

from video_guide.audio import digest
from video_guide.render import OUTPUT, FFMPEG
from video_guide.runtime import CACHE, ROOT

TOKEN=re.compile(r"[^\W_]+",re.UNICODE)
WHISPER_REVISION="536b0662742c02347bc0e980a01041f333bce120"


def tokens(text):
    return [{"text":m.group().lower().replace("ё","е"),"start":m.start(),"end":m.end()} for m in TOKEN.finditer(text)]


def align(text,recording):
    """Use the authored text as truth and ASR words only as time anchors."""
    expected=tokens(text)
    heard=[{**w,"text":t["text"]} for w in recording["words"] for t in tokens(w["word"])]
    matcher=difflib.SequenceMatcher(None,[w["text"] for w in expected],[w["text"] for w in heard],autojunk=False)
    matched={}
    for block in matcher.get_matching_blocks():
        for i in range(block.size):
            matched[block.a+i]=heard[block.b+i]
    coverage=len(matched)/len(expected)
    if coverage<.88:
        raise ValueError(f"Recording does not match script: only {coverage:.1%} of words aligned")
    anchors=sorted(matched)
    output=[]
    for i,word in enumerate(expected):
        if i in matched:
            start,end=matched[i]["start"],matched[i]["end"]
        else:
            where=bisect.bisect_left(anchors,i)
            before=anchors[where-1] if where else -1
            after=anchors[where] if where<len(anchors) else len(expected)
            left=matched[before]["end"] if before>=0 else 0
            right=matched[after]["start"] if after<len(expected) else recording["duration"]
            right=max(left,right)
            weights=[max(1,len(expected[j]["text"])) for j in range(before+1,after)]
            total=sum(weights)
            start=left+(right-left)*sum(weights[:i-before-1])/total
            end=start+(right-left)*weights[i-before-1]/total
        # Whisper can assign adjacent words overlapping timestamps.
        start=max(output[-1]["time_end"] if output else 0,start)
        end=max(start+.001,end)
        output.append({**word,"time_start":start,"time_end":min(recording["duration"],end),"matched":i in matched})
    return output,coverage


def backup():
    destination=CACHE/"releases/before-supplied-narration"
    if destination.exists():
        return
    destination.mkdir(parents=True)
    for source in [ROOT/"video_guide/script.ru.json",CACHE/"audio-index.json",CACHE/"render-index.json",
                   *[OUTPUT/n for n in ("GlaDO_full_guide_ru.mp4","GlaDO_subtitles_ru.srt","timeline.json","quality-report.json")]]:
        if source.exists():
            shutil.copyfile(source,destination/source.name)


def fixed_parts(current_script,reference_script):
    """Keep the supplied WAV boundaries while allowing scene text edits.

    The supplied narration was cut at chapter transitions, not at the current
    text-length boundaries.  Keeping those transitions explicit prevents a
    short edited phrase from moving a whole scene into the neighbouring WAV.
    """

    def paragraphs(script):
        return [shot["text"].strip() for chapter in script["chapters"] for shot in chapter["shots"]]

    old_paragraphs=paragraphs(reference_script)
    new_paragraphs=paragraphs(current_script)
    if len(old_paragraphs)!=len(new_paragraphs):
        raise ValueError("Reference and current scripts must contain the same scenes")
    chapter_starts={}
    position=0
    for chapter in current_script["chapters"]:
        chapter_starts[chapter["id"]]=position
        position+=len(chapter["shots"])
    split_before=("09-finance-import","18-reviews","26-support")
    cuts=[chapter_starts[chapter_id] for chapter_id in split_before]
    cuts.append(len(new_paragraphs))
    starts=[0]+cuts[:-1]
    return [
        "\n\n".join(new_paragraphs[start:end])+ ("\n" if end==len(new_paragraphs) else "\n\n")
        for start,end in zip(starts,cuts)
    ]


def import_recordings(run,recordings,script_path,reference_script_path=None):
    backup()
    script=json.loads(script_path.read_text(encoding="utf-8"))
    folder=OUTPUT/"source-audio"
    if script["voice"]["engine"]=="external":
        previous=folder/"import-manifest.json"
        if previous.exists():
            previous=json.loads(previous.read_text(encoding="utf-8"))
            if [r["sha256"] for r in previous["sources"]]==[r["sha256"] for r in recordings]:
                recorded_script=folder/"recorded-script.json"
                if not recorded_script.exists():
                    recorded_script=CACHE/"releases/before-supplied-narration/script.ru.json"
                original=json.loads(recorded_script.read_text(encoding="utf-8"))
                recorded_shots={c["id"]:{s["view"]:s["text"] for s in c["shots"]} for c in original["chapters"]}
                for chapter in script["chapters"]:
                    for shot in chapter["shots"]:
                        shot["text"]=recorded_shots[chapter["id"]][shot["view"]]
    recorded_script=json.dumps(script,ensure_ascii=False,indent=2)+"\n"
    prepared=folder/"prepared"/digest({"sources":[r["sha256"] for r in recordings],"script":script})
    prepared.mkdir(parents=True,exist_ok=True)
    original_text="\n\n".join(s["text"].strip() for c in script["chapters"] for s in c["shots"])+"\n"
    from video_guide.voiceover_text import split_for_tts
    parts=split_for_tts(original_text)
    if reference_script_path:
        reference_script=json.loads(Path(reference_script_path).read_text(encoding="utf-8"))
        parts=fixed_parts(script,reference_script)
    if len(parts)!=len(recordings):
        raise ValueError("The four recordings must correspond to the exported 10000-character text parts")
    aligned=[]; offset=0; character=0; coverage=[]; audio_bytes=[]; params=None
    for text,recording in zip(parts,recordings):
        words,ratio=align(text,recording)
        coverage.append({"part":recording["part"],"word_coverage":ratio,"words":len(words),"duration":recording["duration"]})
        aligned.extend({**w,"start":w["start"]+character,"end":w["end"]+character,"time_start":w["time_start"]+offset,"time_end":w["time_end"]+offset} for w in words)
        with wave.open(recording["source"],"rb") as handle:
            current=(handle.getnchannels(),handle.getsampwidth(),handle.getframerate(),handle.getcomptype())
            if params and params!=current:
                raise ValueError("All WAV parts must have the same PCM format")
            params=current
            audio_bytes.append(handle.readframes(handle.getnframes()))
        character+=len(text);offset+=recording["duration"]
    channels,width,rate,compression=params
    if compression!="NONE" or rate%30:
        raise ValueError("Use PCM WAV at a sample rate divisible by 30")
    original_pcm=b"".join(audio_bytes)
    scenes=[];cursor=0
    for chapter in script["chapters"]:
        for number,shot in enumerate(chapter["shots"],1):
            text=shot["text"].strip();start=original_text.index(text,cursor);end=start+len(text);cursor=end
            words=[w for w in aligned if w["start"]>=start and w["end"]<=end]
            assert words
            # Every transition must have reliable anchors near both ends.
            if not any(w["matched"] for w in words[:4]) or not any(w["matched"] for w in words[-4:]):
                raise ValueError("Uncertain scene boundary: "+chapter["id"]+" / "+shot["view"])
            scenes.append({"key":chapter["id"]+f"-{number:02}","shot":shot,"start_char":start,"end_char":end,"words":words})
    boundaries=[0]+[(a["words"][-1]["time_end"]+b["words"][0]["time_start"])/2 for a,b in zip(scenes,scenes[1:])]+[offset]
    edits=[]
    # This recorded transition points to operator material excluded from the seller film.
    for index,scene in enumerate(scenes):
        text=scene["shot"]["text"]
        phrase="Выберите удобный режим и вернёмся к инструментам оператора"
        if phrase in text:
            keep=text.index(phrase)+len("Выберите удобный режим")
            cut_words=[w for w in scene["words"] if w["end"]<=scene["start_char"]+keep]
            cut_start=cut_words[-1]["time_end"]+.06
            cut_end=boundaries[index+1]
            if cut_end<=cut_start:
                raise ValueError("Invalid editorial cut; inspect word alignment")
            edits.append({"start":cut_start,"end":cut_end,"reason":"Remove transition to excluded operator chapters","scene":scene["key"]})
            scene["shot"]["text"]=text[:keep]+"."
            scene["words"]=cut_words
    def edited_time(value):
        return value-sum(max(0,min(value,e["end"])-e["start"]) for e in edits)
    frame_width=channels*width
    pcm=bytearray();last=0
    for edit in edits:
        start=round(edit["start"]*rate);end=round(edit["end"]*rate)
        pcm.extend(original_pcm[last*frame_width:start*frame_width]);last=end
    pcm.extend(original_pcm[last*frame_width:])
    frames=[round(edited_time(value)*30) for value in boundaries]
    assert all(a<b for a,b in zip(frames,frames[1:])),"Scene boundaries must advance"
    manifest={"schema_version":1,"alignment":"known-script + faster-whisper word anchors","model_revision":WHISPER_REVISION,"coverage":coverage,
              "sources":[{**{k:r[k] for k in ("part","sha256","duration")},"file":Path(r["source"]).relative_to(folder).as_posix()} for r in recordings],"edits":edits,"scenes":{}}
    for i,scene in enumerate(scenes):
        start=frames[i]/30;end=frames[i+1]/30;duration=end-start
        wav=prepared/(scene["key"]+".wav");timing_path=wav.with_suffix(".json")
        first=frames[i]*(rate//30);last=frames[i+1]*(rate//30)
        data=bytes(pcm[first*frame_width:last*frame_width])
        data+=b"\0"*max(0,(last-first)*frame_width-len(data))
        with wave.open(str(wav),"wb") as handle:
            handle.setnchannels(channels);handle.setsampwidth(width);handle.setframerate(rate);handle.writeframes(data)
        text=scene["shot"]["text"]
        timed_words=[{**w,"time_start":max(0,edited_time(w["time_start"])-start),"time_end":min(duration,edited_time(w["time_end"])-start)} for w in scene["words"]]
        def span_times(a,b):
            within=[w for w in timed_words if w["end"]>a and w["start"]<b]
            return (within[0]["time_start"],within[-1]["time_end"])
        sentence_rows=[];caption_rows=[];position=0
        from video_guide.audio import sentences
        for sentence in sentences(text):
            local=text.index(sentence,position);position=local+len(sentence)
            a,b=span_times(scene["start_char"]+local,scene["start_char"]+position)
            sentence_rows.append({"start":a,"end":b,"text":sentence})
            at=local
            for group in textwrap.wrap(sentence,width=150,break_long_words=False,break_on_hyphens=False):
                at=text.index(group,at)
                a,b=span_times(scene["start_char"]+at,scene["start_char"]+at+len(group))
                caption_rows.append({"start":a,"end":max(a+.02,b),"text":group});at+=len(group)
        timing={"engine":"external","duration":duration,"video_duration":duration,"sentences":sentence_rows,"captions":caption_rows,"text":text,"words":timed_words}
        assert all(0<=c["start"]<c["end"]<=duration for c in caption_rows),scene["key"]
        assert all(a["end"]<=b["start"]+.001 for a,b in zip(caption_rows,caption_rows[1:])),scene["key"]
        timing_path.write_text(json.dumps(timing,ensure_ascii=False,indent=2),encoding="utf-8")
        audio_hash=sha(wav)
        signature=digest({"pcm":audio_hash,"timing":timing,"version":1})
        manifest["scenes"][scene["key"]]={"signature":signature,"audio":wav.relative_to(folder).as_posix(),"timing":timing_path.relative_to(folder).as_posix(),"audio_sha256":audio_hash,"timing_sha256":sha(timing_path),"text_hash":digest(text),"duration":duration,"external":True}
    manifest["duration"]=frames[-1]/30
    (folder/"recorded-script.json").write_text(recorded_script,encoding="utf-8")
    (folder/"import-manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding="utf-8")
    (folder/"aligned-words.json").write_text(json.dumps(aligned,ensure_ascii=False,indent=2),encoding="utf-8")
    shutil.copyfile(run/"sources.json",folder/"recognition.json")
    script["voice"]={"engine":"external","manifest":"../GlaDO_video_guide/source-audio/import-manifest.json","label":"Озвучка из четырёх WAV пользователя"}
    (ROOT/"video_guide/script.ru.json").write_text(json.dumps(script,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    from video_guide.audio import build_audio
    build_audio(script)
    print("IMPORT READY",len(scenes),"scenes",round(manifest["duration"],2),"seconds",flush=True)
    return manifest


def sha(path):
    hasher=hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda:handle.read(1024*1024),b""):
            hasher.update(block)
    return hasher.hexdigest()


def transcribe_sources(paths):
    signatures=[sha(path) for path in paths]
    profile={"model":"small","engine":"faster-whisper-1.2.1","beam_size":3,"language":"ru","words":True,"version":1}
    run=CACHE/"user-narration"/digest({"sources":signatures,"profile":profile})
    run.mkdir(parents=True,exist_ok=True)
    model=None
    results=[]
    source_folder=OUTPUT/"source-audio/imports"/run.name
    source_folder.mkdir(parents=True,exist_ok=True)
    for number,(source,signature) in enumerate(zip(paths,signatures),1):
        copied=source_folder/f"audio{number}.wav"
        if not copied.exists() or sha(copied)!=signature:
            shutil.copyfile(source,copied)
        with wave.open(str(copied),"rb") as w:
            duration=w.getnframes()/w.getframerate()
        target=run/f"part-{number:02}.json"
        if target.exists():
            result=json.loads(target.read_text(encoding="utf-8"))
            result["source"]=str(copied)
            print("ASR",number,"cached",flush=True)
        else:
            if model is None:
                from faster_whisper import BatchedInferencePipeline, WhisperModel
                from huggingface_hub import snapshot_download
                model_path=snapshot_download("Systran/faster-whisper-small",revision=WHISPER_REVISION,
                    allow_patterns=["config.json","model.bin","tokenizer.json","vocabulary.txt"])
                engine=WhisperModel(model_path,device="cpu",compute_type="int8",cpu_threads=6,num_workers=1,local_files_only=True)
                model=BatchedInferencePipeline(engine)
            print("ASR",number,"started",round(duration,2),"seconds",flush=True)
            import numpy as np
            decoded=subprocess.run([FFMPEG,"-nostdin","-v","error","-i",str(copied),"-f","f32le","-ac","1","-ar","16000","pipe:1"],capture_output=True,check=True).stdout
            samples=np.frombuffer(decoded,dtype=np.float32).copy()
            segments,info=model.transcribe(samples,language="ru",beam_size=3,batch_size=4,word_timestamps=True,condition_on_previous_text=False,temperature=0,
                initial_prompt="Гладо, Вайлдберриз, Вера, репрайсер, автобиддер, юнит-экономика, ДРР, CPO, API.")
            result={"part":number,"source":str(copied),"sha256":signature,"duration":duration,"segments":[],"words":[],"profile":profile}
            last=time.monotonic()
            for segment in segments:
                result["segments"].append({"start":segment.start,"end":segment.end,"text":segment.text})
                for word in segment.words or []:
                    result["words"].append({"word":word.word,"start":word.start,"end":word.end,"probability":word.probability})
                if time.monotonic()-last>20:
                    print("ASR",number,f"{segment.end:.1f}/{duration:.1f}",flush=True)
                    last=time.monotonic()
            target.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
            print("ASR",number,"complete",len(result["words"]),"words",flush=True)
        results.append(result)
    (run/"sources.json").write_text(json.dumps({"parts":results},ensure_ascii=False,indent=2),encoding="utf-8")
    print("TRANSCRIPTION READY",run,flush=True)
    return run,results


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--sources",nargs=4,type=Path,required=True)
    parser.add_argument("--transcribe-only",action="store_true")
    parser.add_argument("--script",type=Path,default=ROOT/"video_guide/script.ru.json",help="Input script matching the recording; activates imported narration in video_guide/script.ru.json")
    parser.add_argument("--reference-script",type=Path,help="Previous script used to split the supplied 10k narration parts")
    args=parser.parse_args()
    run,recordings=transcribe_sources(args.sources)
    if not args.transcribe_only:
        import_recordings(run,recordings,args.script,args.reference_script)


if __name__=="__main__":
    main()
