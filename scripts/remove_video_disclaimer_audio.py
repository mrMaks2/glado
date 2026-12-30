"""Remove explicit sandbox/test-disclaimer phrases from the supplied narration."""

from __future__ import annotations

import json
import re
import shutil
import wave
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = ROOT.parent
INPUT_DIR = PROJECT_ROOT / "audio" / "v2"
OUTPUT_DIR = PROJECT_ROOT / "audio" / "v2-edited"
RUN_DIR = ROOT / ".video-guide" / "user-narration" / "af1cb23f8375657cedc910ac"

REMOVALS = {
    1: [
        "учебный магазин одежды вера все товары покупатели цифры и операции созданы специально для демонстрации",
        "а вместо внешней площадки используется отдельный тестовый контур поэтому можно спокойно показать изменения карточек цен и ставок никакие действия из записей не затрагивают реальный магазин",
        "учебную",
        "в учебной записи мы показываем запрос на тестовый адрес реальные письма из этого контура наружу не отправляются",
        ("учебному", 0),
        ("учебной", 1),
        ("учебного", 0),
    ],
    2: [
        "в тестовом контуре можно специально задержать подтверждение изменения",
        "в учебном сценарии",
        "в учебной среде запись уйдет только в симулятор",
        ("учебный", 0),
        ("учебной", 1),
    ],
    3: [
        "в учебном контуре ответ сохранится только в симуляторе площадки",
        "в учебном контуре мы показываем интерфейс выбора и историю но не выполняем настоящий платеж внешнему провайдеру",
        "в записи используются только открытые тестовые реквизиты реальные пароли и токены никогда не должны попадать в обучающие материалы",
        ("учебной", 0),
        ("учебный", 0),
        ("учебном", 1),
    ],
    4: [
        ("учебном", 0),
    ],
}


def norm(value: str) -> str:
    return re.sub(r"[^а-яa-z0-9]+", "", value.lower().replace("ё", "е"))


def find_interval(words: list[dict], phrase: str, occurrence: int = 0) -> tuple[float, float]:
    target = [norm(word) for word in phrase.split()]
    actual = [norm(word["word"]) for word in words]
    found = 0
    for index in range(len(actual) - len(target) + 1):
        if actual[index : index + len(target)] == target:
            if found == occurrence:
                return max(0.0, float(words[index]["start"]) - 0.10), float(words[index + len(target) - 1]["end"]) + 0.14
            found += 1
    raise RuntimeError(f"Narration phrase was not found: {phrase} (occurrence {occurrence})")


def merge(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    result: list[tuple[float, float]] = []
    for start, end in sorted(intervals):
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def remove_intervals(source: Path, destination: Path, intervals: list[tuple[float, float]]) -> None:
    with wave.open(str(source), "rb") as reader:
        params = reader.getparams()
        frame_rate = reader.getframerate()
        total_frames = reader.getnframes()
        raw = reader.readframes(total_frames)
    bytes_per_frame = params.sampwidth * params.nchannels
    keep: list[bytes] = []
    cursor = 0
    for start, end in intervals:
        first = max(cursor, min(total_frames, round(start * frame_rate)))
        last = max(first, min(total_frames, round(end * frame_rate)))
        keep.append(raw[cursor * bytes_per_frame : first * bytes_per_frame])
        cursor = last
    keep.append(raw[cursor * bytes_per_frame :])
    destination.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(destination), "wb") as writer:
        writer.setparams(params)
        writer.writeframes(b"".join(keep))


def main() -> None:
    if OUTPUT_DIR.exists():
        shutil.rmtree(OUTPUT_DIR)
    OUTPUT_DIR.mkdir(parents=True)
    all_intervals = {}
    for part, phrases in REMOVALS.items():
        recognition = json.loads((RUN_DIR / f"part-{part:02}.json").read_text(encoding="utf-8"))
        intervals = merge([
            find_interval(recognition["words"], item[0], item[1]) if isinstance(item, tuple) else find_interval(recognition["words"], item)
            for item in phrases
        ])
        source = INPUT_DIR / f"audio{part}.wav"
        destination = OUTPUT_DIR / source.name
        remove_intervals(source, destination, intervals)
        all_intervals[part] = intervals
        print(f"audio{part}: removed " + ", ".join(f"{a:.2f}-{b:.2f}s" for a, b in intervals))
    for part in range(1, 5):
        if part not in all_intervals:
            shutil.copyfile(INPUT_DIR / f"audio{part}.wav", OUTPUT_DIR / f"audio{part}.wav")
    (OUTPUT_DIR / "edit-manifest.json").write_text(json.dumps({"source": str(INPUT_DIR), "intervals": all_intervals}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
