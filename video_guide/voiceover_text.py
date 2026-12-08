"""Export narration-only text for manual generation in an external TTS service."""

import csv
import io
import json
import zipfile

from video_guide.render import OUTPUT, srt_time
from video_guide.runtime import CACHE, ROOT


def export_text(script):
    target=OUTPUT/"voiceover-text"
    target.mkdir(parents=True,exist_ok=True)
    paths=[]

    def write(relative,text):
        path=target/relative
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(text,encoding="utf-8")
        paths.append(path)

    rendered_path=CACHE/"render-index.json"
    rendered=json.loads(rendered_path.read_text(encoding="utf-8")) if rendered_path.exists() else {}
    elapsed=0
    rows=[]
    all_text=[]
    for chapter in script["chapters"]:
        paragraphs=[]
        for index,shot in enumerate(chapter["shots"]):
            key=chapter["id"]+f"-{index+1:02}"
            text=shot["text"].strip()
            paragraphs.append(text)
            write("scenes/"+key+".txt",text+"\n")
            clips=rendered.get(chapter["id"],[])
            length=clips[index]["duration"] if index<len(clips) else 0
            rows.append([key,chapter["title"],shot["caption"],srt_time(elapsed),round(length,3),len(text),key+".mp3"])
            elapsed+=length
        chapter_text="\n\n".join(paragraphs)
        write("chapters/"+chapter["id"]+".txt",chapter_text+"\n")
        all_text.extend(paragraphs)
    write("all-text.txt","\n\n".join(all_text)+"\n")
    manifest=io.StringIO(newline="")
    writer=csv.writer(manifest,delimiter=";",lineterminator="\n")
    writer.writerow(["ID сцены","Глава","Подпись на экране","Начало в текущем видео","Длительность текущей сцены, сек.","Символов","Имя аудиофайла"])
    writer.writerows(rows)
    write("scene-index.csv","\ufeff"+manifest.getvalue())
    write("README.txt", """Тексты для самостоятельной озвучки GlaDO

all-text.txt — весь текст диктора без заголовков и служебных подписей.
chapters/ — по одному текстовому файлу на главу.
scenes/ — по одному короткому тексту на сцену; удобнее всего для точной замены.
scene-index.csv — связь файлов с главами и временем в текущем видео.

Откройте TXT, скопируйте только его содержимое в выбранный сервис озвучки.
Сначала проверьте один фрагмент, затем используйте тот же голос и темп.
Для замены по сценам сохраняйте записи с тем же именем:
scenes/01-start-01.txt -> 01-start-01.mp3 (также подходит WAV).
Для замены по главам: chapters/01-start.txt -> 01-start.mp3.
Заголовки, имена файлов и таблицу озвучивать не нужно.

Исходный текст уже содержит фонетические написания «Гладо» и «Вайлдберриз».
Не ускоряйте речь ради старой длительности: монтаж можно подогнать под голос.
Время в CSV относится к текущему фильму; после замены озвучки оно изменится.
Сохраните все записи в одной папке, отдельно от исходного готового видео.
Качество, доступность скачивания и условия использования зависят от сервиса.
""")
    archive=OUTPUT/"GlaDO_voiceover_texts.zip"
    with zipfile.ZipFile(archive,"w",compression=zipfile.ZIP_DEFLATED) as handle:
        for path in paths:
            handle.write(path,path.relative_to(target))
    print(f"VOICEOVER TEXT: {len(script['chapters'])} chapters, {len(rows)} scenes, {archive.name}",flush=True)
    return target


if __name__=="__main__":
    export_text(json.loads((ROOT/"video_guide/script.ru.json").read_text(encoding="utf-8")))
