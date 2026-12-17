"""Проверка украинской версии мини-аппа (index.uk.html и списки lists.js). Без сети и браузера, ~1 с.

Запуск из корня репозитория:   python tests/test_uk.py

Что проверяет:
1. index.uk.html собран из текущего index.html (иначе: python tools/build_uk.py).
2. В index.uk.html не осталось русского текста: буквы ы/э/ъ/ё, типично русские слова
   (tools/build_uk.py → RU_WORDS) или слова, которых нет ни в одном украинском переводе словаря.
3. Сама проверка не сломана: если убрать из словаря «Самопомощь», она это замечает.
4. В lists.js (эмоции, триггеры, потребности) у каждого пункта есть украинский вариант без русских букв и слов.
Код выхода 1, если есть проблемы.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_uk as b  # noqa: E402

problems: list[str] = []


def check(ok: bool, text: str) -> None:
    print(("  ✓ " if ok else "  ✗ ") + text)
    if not ok:
        problems.append(text)


print("1. index.uk.html")
out, left = b.render()
cur = b.DST.read_text(encoding="utf-8")
check(cur.replace("\r\n", "\n") == out.replace("\r\n", "\n"), "собран из текущего index.html (иначе: python tools/build_uk.py)")
check(not left, "нет непереведённого текста" + ("" if not left else ":\n      " + "\n      ".join(left[:40])))

print("2. проверка ловит пропуски")
saved = {k: b.UK.pop(k) for k in ("Самопомощь", "Поддержка", "синхронизировано")}
miss = b.render()[1]
b.UK.update(saved)
check(all(k in miss for k in saved), "без перевода «Самопомощь», «Поддержка», «синхронизировано» — замечены")
check(not b.russian_left('"Новий запис" "Щоденник вдячності" "Дбайливість до себе — теж сила"'), "украинский текст не считается русским")
check(bool(b.russian_left('"Что я чувствую" "Психологический дневник"')), "русский текст без ы/э/ъ/ё замечен")

print("3. lists.js")
s = (ROOT / "app/static/lists.js").read_text(encoding="utf-8")
lists = json.loads(s[s.index("=") + 1:].strip().rstrip(";"))
pairs: list[tuple[str, str]] = []


def walk(x) -> None:
    if isinstance(x, dict):
        if "ru" in x:
            pairs.append((x["ru"], x.get("uk", "")))
        for v in x.values():
            walk(v)
    elif isinstance(x, list):
        if len(x) == 2 and all(isinstance(i, str) for i in x):
            pairs.append((x[0], x[1]))
            return
        for v in x:
            walk(v)


walk(lists)
bad = [f"{ru} → «{uk}»" for ru, uk in pairs
       if not uk.strip() or b.RU_ONLY.search(uk) or any(w.lower() in b.RU_WORDS for w in b.WORD.findall(uk))]
check(len(pairs) > 100 and not bad, f"{len(pairs)} пунктов с украинским вариантом" + ("" if not bad else ":\n      " + "\n      ".join(bad)))

print()
print("Проблем не найдено ✅" if not problems else f"Проблем: {len(problems)} ❌")
sys.exit(1 if problems else 0)
