"""Track backend behaviour separately from the captured browser frame identity."""

import json
from pathlib import Path

from video_guide.audio import digest
from video_guide.runtime import CACHE, ROOT


def backend_sources(chapter):
    mapping=json.loads((ROOT/"video_guide/source-map.json").read_text(encoding="utf-8"))
    patterns=[*mapping["shared"],*mapping["chapters"].get(chapter["id"],[])]
    patterns += ["video_guide/runtime.py", "video_guide/seed.py", "wb_simulator/server.py", "wb_simulator/settings.py"]
    result={}
    import hashlib
    for pattern in patterns:
        paths=sorted(ROOT.glob(pattern))
        if not paths:
            result[pattern]="MISSING"
        for path in paths:
            if path.is_file():
                result[path.relative_to(ROOT).as_posix()]=hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def recorded_sources():
    result={}
    baseline=ROOT/"video_guide/references/source-baseline.json"
    if baseline.exists():
        result.update(json.loads(baseline.read_text(encoding="utf-8")))
    current=CACHE/"sources-index.json"
    if current.exists():
        result.update(json.loads(current.read_text(encoding="utf-8")))
    return result


def stale(chapter):
    previous=recorded_sources().get(chapter["id"])
    return previous is not None and previous!=digest(backend_sources(chapter))


def remember(chapter):
    path=CACHE/"sources-index.json"
    values=json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    values[chapter["id"]]=digest(backend_sources(chapter))
    path.write_text(json.dumps(values,indent=2)+"\n",encoding="utf-8")
