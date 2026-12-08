"""Generate one cached GenAPI TTS preview; the key is read from the environment."""

import argparse
import hashlib
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import requests

from video_guide.render import FFMPEG, OUTPUT, media_duration

API="https://api.gen-api.ru/api/v1"


def generate(text_file, voice="nova", speed=1.0, model="tts"):
    text=Path(text_file).read_text(encoding="utf-8").strip()
    if not text or len(text)>4000:
        raise ValueError("A preview must contain 1..4000 characters")
    key=os.environ.get("GENAPI_API_KEY","")
    if not key:
        raise RuntimeError("Set GENAPI_API_KEY in this process environment")
    target=OUTPUT/"voice-comparison"
    target.mkdir(exist_ok=True)
    if model not in {"tts","tts-hd","tts-turbo"}:
        raise ValueError("Only documented TTS models are supported")
    if model=="tts-turbo" and speed!=1.0:
        raise ValueError("GenAPI Turbo does not expose a speech speed parameter")
    stem=f"genapi-{voice}" if model=="tts" else f"genapi-{model}-{voice}"
    output=target/(stem+".mp3")
    original=target/(stem+"-original.mp3")
    report_file=target/(stem+".json")
    signature=hashlib.sha256(json.dumps({"text":text,"voice":voice,"speed":speed,"model":model},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    report=json.loads(report_file.read_text(encoding="utf-8")) if report_file.exists() else {}
    if report.get("signature")!=signature:
        report={"signature":signature,"provider":"GenAPI","model":model,"voice":voice,"speed":speed,"characters":len(text),"text_sha256":hashlib.sha256(text.encode()).hexdigest(),"created_at":datetime.now(timezone.utc).isoformat()}

    def save():
        report_file.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")

    def authenticated(method,path,**kwargs):
        response=requests.request(method,API+path,headers={"Authorization":"Bearer "+key},timeout=(15,60),allow_redirects=False,**kwargs)
        if not response.ok:
            report["http_status"]=response.status_code
            report["status"]="http_error"
            save()
            raise RuntimeError(f"GenAPI returned HTTP {response.status_code}; no automatic resubmission")
        return response.json()

    if report.get("status")=="downloaded" and output.exists():
        print("GENAPI cached",output.name,flush=True)
        return output
    if not report.get("request_id"):
        if model=="tts-turbo":
            payload={"text":text,"voice":voice,"stability":0.5,"similarity_boost":0.75,"style":0,"is_sync":False}
        else:
            payload={"input":text,"voice":voice,"response_format":"mp3","speed":speed,"is_sync":False}
        response=authenticated("POST","/networks/"+model,json=payload)
        request_id=response.get("request_id")
        if not str(request_id or "").isdigit():
            raise RuntimeError("GenAPI did not return a request ID; inspect the generation in your account before retrying")
        report["request_id"]=request_id
        report["status"]=response.get("status","processing")
        save()
        print("GENAPI submitted",request_id,"characters",len(text),"voice",voice,flush=True)
    deadline=time.monotonic()+900
    while True:
        try:
            response=authenticated("GET","/request/get/"+str(report["request_id"]))
        except requests.RequestException:
            if time.monotonic()>deadline:
                raise TimeoutError("Could not retrieve the saved GenAPI request; no new generation was submitted")
            print("GENAPI polling connection interrupted; retrying the saved request ID",flush=True)
            time.sleep(10)
            continue
        status=response.get("status")
        report["status"]=status
        if "cost" in response:
            report["reported_cost"]=response["cost"]
        if "runtime" in response:
            report["runtime_seconds"]=response["runtime"]
        save()
        print("GENAPI status",status,"progress",response.get("progress"),flush=True)
        if status=="success":
            results=response.get("result") or []
            url=next((item for item in results if isinstance(item,str) and item.startswith("https://")),None)
            if not url:
                raise RuntimeError("Generation succeeded but no HTTPS audio result was returned")
            host=urlsplit(url).hostname or ""
            if host in {"localhost","127.0.0.1","::1"}:
                raise RuntimeError("Unexpected local media URL")
            # Download with a separate request: never send the API credential to storage.
            audio=requests.get(url,timeout=(15,90))
            audio.raise_for_status()
            original.write_bytes(audio.content)
            subprocess.run([FFMPEG,"-hide_banner","-nostdin","-v","error","-y","-i",str(original),"-af","loudnorm=I=-16:TP=-1.5:LRA=7","-c:a","libmp3lame","-b:a","192k",str(output)],check=True)
            report.update(status="downloaded",duration_seconds=media_duration(output),bytes=output.stat().st_size,sha256=hashlib.sha256(output.read_bytes()).hexdigest(),download_host=host)
            save()
            print("GENAPI AUDIO READY",output.name,report["duration_seconds"],"seconds",flush=True)
            return output
        if status in {"error","failed","cancelled"}:
            details=json.dumps(response.get("full_response") or response.get("result") or [],ensure_ascii=False).replace(key,"[redacted]")[:1500]
            report["error_detail"]=details
            save()
            raise RuntimeError("GenAPI generation ended with status "+str(status)+": "+details)
        if time.monotonic()>deadline:
            raise TimeoutError("Generation is still pending; rerun this preview to poll its saved request ID")
        time.sleep(10)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--text",type=Path,default=OUTPUT/"voiceover-text/scenes/01-start-01.txt")
    parser.add_argument("--voice",choices=("alloy","echo","fable","onyx","nova","shimmer","Alice","George"))
    parser.add_argument("--speed",type=float,default=1.0)
    parser.add_argument("--model",choices=("tts","tts-hd","tts-turbo"),default="tts")
    args=parser.parse_args()
    voice=args.voice or ("Alice" if args.model=="tts-turbo" else "nova")
    generate(args.text,voice,args.speed,args.model)
