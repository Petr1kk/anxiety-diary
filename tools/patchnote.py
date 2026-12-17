"""Собирает патчноут для канала: что изменилось между двумя версиями.

Запускается на сервере из /usr/local/bin/anxiety-deploy (только стандартная библиотека):
    python3 tools/patchnote.py <старый sha> <новый sha> data/patchnote

Пишет <папка>/patchnote.json и копирует туда картинки до/после.
Само сообщение в канал отправляет бот (app/patchnote.py), когда перезапустится.

Описание «по-человечески» и картинки лежат в patchnotes/<дата>-<тема>/note.md.
В note.md: обычный текст, строки «## Заголовок», «- пункт», картинки как ![Подпись](файл.jpg).
Берутся только папки, которые изменились в этом обновлении.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

AREAS = [  # (начало пути, название раздела) — первое совпадение
    ("app/static/", "Мини-апп (экраны)"),
    ("app/", "Бот и сервер"),
    ("tools/uk_dict", "Перевод на украинский"),
    ("tools/", "Инструменты"),
    ("tests/", "Автотесты"),
    (".github/", "Автообновление"),
    ("patchnotes/", "Патчноуты"),
    ("docs/", "Документы"),
]


def git(*a: str) -> str:
    return subprocess.run(["git", *a], capture_output=True, text=True, encoding="utf-8", check=True).stdout


def area(path: str) -> str:
    for pre, name in AREAS:
        if path.startswith(pre):
            return name
    return "Прочее"


def main(old: str, new: str, out: Path) -> None:
    new = git("rev-parse", "--short", new).strip()
    try:
        old = git("rev-parse", "--short", old).strip()
        rng = f"{old}..{new}"
    except subprocess.CalledProcessError:
        old, rng = "", new + "~1.." + new
    commits = []
    for rec in git("log", "--no-merges", "--format=%h%x1f%s%x1f%b%x1e", rng).split("\x1e"):
        if rec.strip():
            sha, subj, body = (rec.strip("\n").split("\x1f") + ["", ""])[:3]
            points: list[str] = []
            for l in body.splitlines():
                if l.startswith("- "):
                    points.append(l[2:].strip())
                elif l.startswith("  ") and points and l.strip():  # перенос строки внутри пункта
                    points[-1] += " " + l.strip()
            commits.append({"sha": sha, "subject": subj.strip(), "points": points})
    base = old or new + "~1"
    areas: dict[str, dict] = {}
    files = ins = dels = 0
    for line in git("diff", "--numstat", base, new).splitlines():
        a, d, path = line.split("\t", 2)
        a, d = (int(a), int(d)) if a != "-" else (0, 0)  # «-» = картинка или другой бинарный файл
        x = areas.setdefault(area(path), {"name": area(path), "files": 0, "ins": 0, "dels": 0})
        x["files"] += 1; x["ins"] += a; x["dels"] += d
        files += 1; ins += a; dels += d
    # описания и картинки
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    notes, images = [], []
    dirs = sorted({str(Path(p).parent) for p in git("diff", "--name-only", "--diff-filter=AM", base, new).splitlines()
                   if p.startswith("patchnotes/") and p.count("/") >= 2})
    for d in dirs:
        md = Path(d) / "note.md"
        if not md.exists():
            continue
        text = md.read_text(encoding="utf-8")
        for cap, fn in re.findall(r"!\[([^\]]*)\]\(([^)]+)\)", text):
            src = Path(d) / fn
            if src.exists():
                dst = f"{len(images) + 1:02d}{src.suffix.lower()}"
                shutil.copy(src, out / dst)
                images.append({"file": dst, "caption": cap})
        text = re.sub(r"!\[[^\]]*\]\([^)]+\)\s*", "", text).strip()
        if text:
            notes.append(text)
    data = {"old": old, "new": new, "date": datetime.now(ZoneInfo(os.environ.get("TZ_NAME", "Europe/Kyiv"))).strftime("%d.%m.%Y %H:%M"),
            "commits": commits, "files": files, "ins": ins, "dels": dels,
            "areas": sorted(areas.values(), key=lambda x: -(x["ins"] + x["dels"])),
            "notes": notes, "images": images}
    (out / "patchnote.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Патчноут {old or '?'} -> {new}: коммитов {len(commits)}, файлов {files}, картинок {len(images)}")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
