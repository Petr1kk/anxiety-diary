"""Украинские тексты справки и бота: нет русских букв и типичных русских слов, у каждой русской фразы есть перевод.

Запуск:  python tests/test_uk_texts.py   → «Проблем не найдено» или список проблем (код выхода 1).
Без сети и без сервера: читает app/static/help*.html, tools/uk_help.py, app/uk_bot.py, app/main.py.
"""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "app"))
from uk_help import HELP  # noqa: E402
import uk_bot  # noqa: E402

RU_LETTERS = re.compile(r"[ыэъёЫЭЪЁ]")
# слова, которых нет в украинском (в украинском: що, це, як, або, якщо, лише, немає, є, ще, коли, зараз, можна…)
RU_WORDS = ("и что это как или если только нет есть ещё когда сейчас можно нужно чтобы его её тебя будет пока "
            "также дневник дневника дневнике запись записей удалить настройки настройках приложение приложения "
            "ошибка ошибок сообщение сообщения пользователь пользователей человек доверенный ссылка ссылку "
            "сервере хранится хранятся сброшен сбросить поставь включить выключить итог подвести открыть открой "
            "кнопкой отправить отправь прислать пришлёт спасибо привет").split()
RU_WORD = re.compile(r"(?<![А-Яа-яЁёІіЇїЄєҐґ’'])(" + "|".join(RU_WORDS) + r")(?![А-Яа-яЁёІіЇїЄєҐґ’'])", re.I)
CYR = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ]")

problems: list[str] = []


def russian(text: str) -> str | None:
    """Что выдаёт русский текст (буква или слово), иначе None. Слова пользователя в «ёлочках» не проверяем."""
    t = re.sub(r"«[^«»]*»", "", text)
    m = RU_LETTERS.search(t) or RU_WORD.search(t)
    return m.group(0) if m else None


def visible_text(html: str) -> str:
    html = re.sub(r"<!--.*?-->|<style.*?</style>|<script.*?</script>", " ", html, flags=re.S)
    return re.sub(r"<[^>]+>", "\n", html)


# --- 1. справка: каждая русская фраза help.html есть в словаре, help.uk.html без русского
RUN = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ«(][^<>\"`'{}$\n]*")  # как в tools/build_uk.py
help_ru = re.sub(r"<!--.*?-->", "", (ROOT / "app/static/help.html").read_text(encoding="utf-8"), flags=re.S)
for m in RUN.finditer(help_ru):
    key = re.sub(r"\s+", " ", m.group(0).strip())
    if re.search("[А-Яа-яЁё]", key) and key not in HELP:
        problems.append(f"help.html: нет перевода в tools/uk_help.py: {key[:90]!r}")
help_uk = (ROOT / "app/static/help.uk.html").read_text(encoding="utf-8")
if '<html lang="uk">' not in help_uk:
    problems.append('help.uk.html: нет <html lang="uk"> (пересобери: python tools/build_uk.py)')
for line in visible_text(help_uk).splitlines():
    bad = russian(line)
    if bad:
        problems.append(f"help.uk.html: русское «{bad}» в строке: {line.strip()[:90]!r}")
if help_ru.count('id="privacy"') != 1 or help_uk.count('id="privacy"') != 1:
    problems.append("справка: раздел id=\"privacy\" должен быть ровно один (ссылка /help#privacy)")

# --- 2. словари: у каждого ключа ru есть непустой uk без русского
for name, d in (("tools/uk_help.py", HELP), ("app/uk_bot.py", uk_bot.UK)):
    for k, v in d.items():
        if not isinstance(v, str) or not v.strip():
            problems.append(f"{name}: пустой перевод для {k[:60]!r}")
            continue
        bad = russian(v)
        if bad:
            problems.append(f"{name}: русское «{bad}» в переводе: {v[:90]!r}")

# --- 3. сообщения бота: каждая русская строка app/main.py после uk_bot.tr() без русского
# Не проверяем: докстринги, журнал (log.*), ответы HTTP (web.*), словарь UA_RU,
# сообщения в канал патчноутов (у канала нет языка) и подпись кнопки меню (общая для всех, см. SKIP).
SKIP_FUNCS = {"patch_connect", "patch_on_start", "on_my_member", "on_patch_cmd", "main"}
SKIP_CALLS = re.compile(r"^(log\.|logging\.|web\.|errlog\.|raise)")
SKIP_TEXT = {"Дневник"}  # MenuButtonWebApp(text="Дневник") — одна кнопка на всех, перевод — отдельная задача
SKIP_NAMES = {"UA_RU", "SHARE_HTML", "TABLE_HEAD"}

src = (ROOT / "app/main.py").read_text(encoding="utf-8")
tree = ast.parse(src)
parent: dict[int, ast.AST] = {}
for node in ast.walk(tree):
    for ch in ast.iter_child_nodes(node):
        parent[id(ch)] = node


def skipped(node: ast.AST) -> bool:
    p = parent.get(id(node))
    while p is not None:
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef)) and p.name in SKIP_FUNCS:
            return True
        if isinstance(p, ast.Call) and SKIP_CALLS.match(ast.unparse(p.func)):
            return True
        if isinstance(p, ast.Raise):
            return True
        if isinstance(p, ast.Assign) and any(isinstance(t, ast.Name) and t.id in SKIP_NAMES for t in p.targets):
            return True
        p = parent.get(id(p))
    return False


def docstring_ids() -> set[int]:
    out = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            out.add(id(body[0].value))
    return out


DOCS = docstring_ids()
texts: list[tuple[int, str]] = []
for node in ast.walk(tree):
    if isinstance(node, ast.JoinedStr):
        if skipped(node):
            continue
        buf = ""
        for part in node.values:
            if isinstance(part, ast.Constant):
                buf += str(part.value)
            else:
                buf += "X" if buf.endswith("«") else "7"  # подстановка: слова пользователя в «…» или число
        if CYR.search(buf):
            texts.append((node.lineno, buf))
    elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in DOCS:
        if isinstance(parent.get(id(node)), ast.JoinedStr) or skipped(node) or not CYR.search(node.value):
            continue
        if node.value.strip() in SKIP_TEXT or "<" in node.value:  # HTML-шаблоны страницы психолога — ниже
            continue
        texts.append((node.lineno, node.value))

for line, text in texts:
    bad = russian(uk_bot.tr(text))
    if bad:
        problems.append(f"app/main.py:{line}: бот на uk оставит русское «{bad}»: {uk_bot.tr(text)[:90]!r}")

# --- 4. страница психолога на uk (заготовка без записей)
ns: dict = {}
for node in tree.body:
    if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("SHARE_HTML", "TABLE_HEAD") for t in node.targets):
        exec(compile(ast.Module([node], []), "main.py", "exec"), ns)
for name in ("SHARE_HTML", "TABLE_HEAD"):
    if name in ns:
        for ln in visible_text(uk_bot.tr_html(ns[name])).splitlines():
            bad = russian(ln)
            if bad:
                problems.append(f"{name} на uk: русское «{bad}»: {ln.strip()[:90]!r}")

if problems:
    print(f"Проблем: {len(problems)}")
    print("\n".join(problems))
    sys.exit(1)
print(f"Проблем не найдено (справка: {len(HELP)} фраз, бот: {len(uk_bot.UK)} фраз, строк main.py: {len(texts)})")
