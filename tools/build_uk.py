"""Собирает украинскую версию мини-аппа: app/static/index.html → app/static/index.uk.html.

Запуск после любых изменений в index.html:   python tools/build_uk.py
Переводятся только тексты интерфейса из словаря tools/uk_dict.py — записи пользователя не затрагиваются
(они приходят с сервера и в файле страницы их нет).
Скрипт падает, если остался непереведённый русский текст — тогда допиши фразу в uk_dict.py.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from uk_dict import UK  # noqa: E402
from uk_help import HELP  # noqa: E402

SRC = ROOT / "app/static/index.html"
DST = ROOT / "app/static/index.uk.html"
RUN = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ][^<>\"`'{}$\n]*")
RU_ONLY = re.compile(r"[ыэъёЫЭЪЁ]")


def tr(m: re.Match) -> str:
    raw = m.group(0)
    key = re.sub(r"\s+", " ", raw.strip())
    if key in UK:
        lead = raw[: len(raw) - len(raw.lstrip())]
        trail = raw[len(raw.rstrip()):]
        return lead + UK[key] + trail
    return raw


NT = re.compile(r"(<!--NT-->.*?<!--/NT-->)", re.S)   # двуязычные куски (выбор языка) — не переводим


def build_help() -> list[str]:
    """help.html → help.uk.html по словарю tools/uk_help.py."""
    src = (ROOT / "app/static/help.html").read_text(encoding="utf-8")
    run = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ«(][^<>\"`'{}$\n]*")

    def t(m):
        raw = m.group(0); key = re.sub(r"\s+", " ", raw.strip())
        if key in HELP:
            return raw[: len(raw) - len(raw.lstrip())] + HELP[key] + raw[len(raw.rstrip()):]
        return raw
    out = run.sub(t, src).replace('<html lang="ru">', '<html lang="uk">')
    (ROOT / "app/static/help.uk.html").write_text(out, encoding="utf-8")
    body = re.sub(r"<!--.*?-->", "", out, flags=re.S)
    return sorted({re.sub(r"\s+", " ", m.group(0).strip()) for m in run.finditer(body) if RU_ONLY.search(m.group(0))})


def main() -> int:
    left_help = build_help()
    if left_help:
        print("help: не переведено (допиши в tools/uk_help.py):")
        print("\n".join(left_help))
        return 1
    s = SRC.read_text(encoding="utf-8")
    out = "".join(p if p.startswith("<!--NT-->") else RUN.sub(tr, p) for p in NT.split(s))
    out = out.replace('<html lang="ru">', '<html lang="uk">').replace('"ru-RU"', '"uk-UA"').replace("'ru-RU'", "'uk-UA'")
    out = out.replace('location.origin+"/help"', 'location.origin+"/help?lang=uk"').replace('href="/help"', 'href="/help?lang=uk"')
    out = out.replace("<!--UK-BUILD-->", "<!--UK-BUILD: файл собран tools/build_uk.py, руками не править-->")
    # проверка: не осталось ли русского текста вне комментариев
    code = NT.sub("", out)
    code = re.sub(r"<!--.*?-->", "", code, flags=re.S)
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    code = re.sub(r"(?m)(^|[;{}\s])//[^\n]*", r"\1", code)
    left = sorted({re.sub(r"\s+", " ", m.group(0).strip()) for m in RUN.finditer(code) if RU_ONLY.search(m.group(0))})
    DST.write_text(out, encoding="utf-8")
    if left:
        print("Не переведено (допиши в tools/uk_dict.py):")
        print("\n".join(left))
        return 1
    print(f"OK: {DST.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
