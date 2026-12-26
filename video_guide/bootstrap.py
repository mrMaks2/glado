"""Download the pinned local voice once, checking SHA256 before use."""

import hashlib
import json
import shutil
from pathlib import Path
import requests
from video_guide.runtime import CACHE, ROOT


def main():
    metadata=json.loads((ROOT/"video_guide/voice-assets.json").read_text())
    target=CACHE/"models"
    target.mkdir(parents=True,exist_ok=True)
    for name,item in metadata["voices"]["dmitri"].items():
        filename="dmitri-MODEL_CARD.txt" if name=="MODEL_CARD" else name
        destination=target/filename
        previous=ROOT.parent/".audit-tools/video-guide"/filename
        if not destination.exists() and previous.is_file():
            shutil.copyfile(previous,destination)
        if not destination.exists():
            response=requests.get(item["url"],timeout=180)
            response.raise_for_status()
            destination.write_bytes(response.content)
        if hashlib.sha256(destination.read_bytes()).hexdigest()!=item["sha256"]:
            raise RuntimeError("Voice asset checksum mismatch: "+filename)
        print("Verified",filename,flush=True)
    if not (ROOT/"video_guide/assets/product-0.png").exists():
        from video_guide.prepare_assets import main as prepare
        prepare()


if __name__ == "__main__":
    main()
