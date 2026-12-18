"""Собирает украинскую версию мини-аппа: app/static/index.html → app/static/index.uk.html.

Запуск после любых изменений в index.html:   python tools/build_uk.py
Переводятся только тексты интерфейса из словаря tools/uk_dict.py — записи пользователя не затрагиваются
(они приходят с сервера и в файле страницы их нет).
Скрипт падает, если остался непереведённый русский текст (буквы ы/э/ъ/ё, слова из RU_WORDS или слова,
которых нет ни в одном украинском переводе) — тогда допиши фразу в uk_dict.py. Тест: python tests/test_uk.py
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


# Слова, которых нет в украинском (или которые там пишутся иначе). Ловят русский текст без ы/э/ъ/ё.
RU_WORDS = set("""
и или но да нет ли из от к под после между около либо что это эта этот эти как кто тот где здесь когда если чтобы
только тоже также уже ещё еще всё всего всегда никогда снова сразу сначала потом позже пока сейчас сегодня можно нужно
может был была себя тебя меня его она он они чем чего сколько почему зачем очень спасибо пожалуйста привет хорошо плохо
лучше ничего твой мой мои свой новая новое запись записей записать заметки отметка отметки отметить последняя последний
первый первая дневник дневника настроение настроения тревога тревоги помощь поддержка неделя месяц сохранить удалить
изменить отмена закрыть выбрать время человек жизнь чувство чувства работа отдых шаг дней раза минута минуты минут часа
часов года лет дальше начать сделать сделал открыть отправить получилось ошибка попробуй нажми данные устройство ссылка
ссылку отчёт
""".split())
UK_ONLY = re.compile(r"[ІіЇїЄєҐґ’]")
WORD = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ’']+")


# Все слова украинских переводов. Текст страницы после сборки состоит только из них,
# поэтому слово не из этого списка = фраза осталась непереведённой.
UK_VOCAB = {w.lower() for v in UK.values() for w in WORD.findall(v)}
# украинские ключи словаря UA в index.html (перевод входящих данных uk → ru) — это данные, их не переводим
_ua = re.search(r"const UA=\{(.*?)\};", SRC.read_text(encoding="utf-8"), re.S)
UK_VOCAB |= {w.lower().replace("'", "’") for k in re.findall(r'"([^"]+)":', _ua.group(1) if _ua else "") for w in WORD.findall(k)}


def russian_left(text: str, run: re.Pattern = RUN) -> list[str]:
    """Фрагменты, оставшиеся по-русски: буквы ы/э/ъ/ё, русские слова из RU_WORDS
    или слова, которых нет ни в одном украинском переводе словаря."""
    out = set()
    for m in run.finditer(text):
        t = re.sub(r"\s+", " ", m.group(0).strip())
        ws = [w.lower() for w in WORD.findall(t)]
        if UK_ONLY.search(t) and not RU_ONLY.search(t):
            continue  # украинский текст прямо в исходнике (например, словарь UA для входящих данных)
        if RU_ONLY.search(t) or any(w in RU_WORDS or w not in UK_VOCAB for w in ws):
            out.add(t)
    return sorted(out)


def strip_code(out: str) -> str:
    """Убирает двуязычные куски и комментарии — их не проверяем."""
    code = NT.sub("", out)
    code = re.sub(r"<!--.*?-->", "", code, flags=re.S)
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    code = re.sub(r"(?m)(^|[;{}\s])//[^\n]*", r"\1", code)
    return re.sub(r"(?<=[А-Яа-яІіЇїЄєҐґ])'(?=[А-Яа-яІіЇїЄєҐґ])", "’", code)  # м'язах — одно слово


def render() -> tuple[str, list[str]]:
    """Возвращает (текст index.uk.html, список непереведённого)."""
    s = SRC.read_text(encoding="utf-8")
    out = "".join(p if p.startswith("<!--NT-->") else RUN.sub(tr, p) for p in NT.split(s))
    out = out.replace('<html lang="ru">', '<html lang="uk">').replace('"ru-RU"', '"uk-UA"').replace("'ru-RU'", "'uk-UA'")
    out = out.replace('location.origin+"/help"', 'location.origin+"/help?lang=uk"').replace('href="/help"', 'href="/help?lang=uk"')
    out = out.replace("<!--UK-BUILD-->", "<!--UK-BUILD: файл собран tools/build_uk.py, руками не править-->")
    return out, russian_left(strip_code(out))


def main() -> int:
    left_help = build_help()
    if left_help:
        print("help: не переведено (допиши в tools/uk_help.py):")
        print("\n".join(left_help))
        return 1
    out, left = render()
    DST.write_text(out, encoding="utf-8")
    if left:
        print("Не переведено (допиши в tools/uk_dict.py):")
        print("\n".join(left))
        return 1
    print(f"OK: {DST.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
