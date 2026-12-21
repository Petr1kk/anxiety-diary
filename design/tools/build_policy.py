"""Собирает макет политики: берёт <section id="privacy"> из app/static/help.html БЕЗ ПРАВОК
и вставляет в design/variants/policy/template.html -> index.html.
Так текст в макете всегда дословно совпадает с текущим. {{VERSION}} заменяется на «v…» (на сервере подставляется номер версии).
Запуск из корня репозитория: python design/tools/build_policy.py"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
help_html = (ROOT / "app/static/help.html").read_text(encoding="utf-8")
m = re.search(r'<section id="privacy">.*?</section>', help_html, re.S)
assert m, "privacy section not found"
sec = m.group(0).replace("{{VERSION}}", "v…")
tpl = (ROOT / "design/variants/policy/template.html").read_text(encoding="utf-8")
(ROOT / "design/variants/policy/index.html").write_text(tpl.replace("<!--POLICY-->", sec), encoding="utf-8")
print("ok", len(sec), "chars")
