"""Прогресс расшифровки голосовой: элементы и тексты есть в обеих версиях страницы.

Запуск: python tests/test_voice_progress.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RU = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
UK = (ROOT / "app/static/index.uk.html").read_text(encoding="utf-8")

IDS = ["recBusy", "recRetry", "recHint", "recP", "recPT", "recPR", "recPX"]
RU_TEXTS = ["Идёт расшифровка…", "Повторить", "Окно можно закрыть", "Готово · 100%",
            "Расшифровка на сервере сейчас выключена", "Запись слишком длинная",
            "похоже, пропал интернет"]
UK_TEXTS = ["Триває розшифрування…", "Повторити", "Вікно можна закрити", "Готово · 100%",
            "Розшифрування на сервері зараз вимкнене", "Запис занадто довгий",
            "схоже, зник інтернет"]


def main() -> int:
    bad = []
    for page, name in ((RU, "ru"), (UK, "uk")):
        for i in IDS:
            if f'id="{i}"' not in page:
                bad.append(f"{name}: нет #{i}")
    bad += [f"ru: нет «{t}»" for t in RU_TEXTS if t not in RU]
    bad += [f"uk: нет «{t}»" for t in UK_TEXTS if t not in UK]
    # проценты не доходят до 100 сами: потолок 93, 100% ставится только после ответа сервера
    if "TOP=93" not in RU or "TOP*(1-Math.exp(" not in RU:
        bad.append("ru: нет потолка 93% у примерного прогресса")
    if "window.__dictate" not in RU:
        bad.append("ru: окно события не может запустить диктовку")
    for b in bad:
        print("FAIL", b)
    print("OK" if not bad else f"FAIL: {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
