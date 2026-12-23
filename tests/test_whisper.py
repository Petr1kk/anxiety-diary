"""Модель расшифровки: какая работает, когда меняется, язык и лишняя работа.

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_whisper.py
Настоящий app/transcribe.py; библиотека faster_whisper подменена (модели не скачиваются, звук не считается).

Проверяет: пока turbo не скачана — работает small с диска; скачалась — замена, и две модели разом в памяти не бывают;
недокачанная и битая turbo; мало места; обрыв скачивания; запуск не ждёт; язык только ru/uk; начало записи
проходит энкодер один раз; текст не попадает в журнал; off; Windows.
"""
import asyncio
import importlib
import io
import logging
import os
import sys
import tempfile
import threading
import time
import types
from collections import namedtuple
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
fails: list[str] = []
SECRET = "секретный-текст"


def ok(cond, msg):
    print(("  ✅ " if cond else "  ❌ ") + msg)
    if not cond:
        fails.append(msg)


class Arr:
    """Ровно столько от массива numpy, сколько нужно коду: форма и срез по последней оси."""

    def __init__(self, a, b):
        self.a, self.b, self.shape = a, b, (128, b - a)

    def __getitem__(self, k):
        s = k[-1]
        return Arr(self.a + (s.start or 0), min(self.b, self.a + s.stop))


class Lib:
    """Поддельная faster_whisper: помнит, что скачивали, загружали и сколько моделей жило одновременно."""

    def __init__(self):
        self.disk, self.broken = {}, set()
        self.net = lambda name: None          # что делает скачивание
        self.live = self.peak = self.encodes = 0
        self.log, self.asked, self.args = [], [], {}
        self.probs = [("<|ru|>", 0.9)]
        lib = self

        class WhisperModel:
            feature_extractor = types.SimpleNamespace(nb_max_frames=3000)

            def __init__(self, where, **kw):
                name = Path(where).name
                lib.args = kw
                if name in lib.broken:
                    raise RuntimeError("bad file")
                lib.live += 1
                lib.peak = max(lib.peak, lib.live)
                lib.log.append(name)
                self.name = name
                self.model = types.SimpleNamespace(detect_language=lambda out: [lib.probs])

            def __del__(self):
                if hasattr(self, "name"):
                    lib.live -= 1

            def encode(self, part):
                lib.encodes += 1
                return ("enc", part.a, part.b)

            def transcribe(self, audio, language=None, **kw):
                """как в 1.2.1: язык → первый отрезок → следующие"""
                n = len(audio)
                feats = Arr(0, n)
                lang, prob, _ = self.detect_language(features=feats, language_detection_segments=1)
                self.used = []

                def go():
                    for a in range(0, n - 1, 3000):
                        self.used.append(self.encode(Arr(a, min(a + 3000, n - 1))))
                        yield types.SimpleNamespace(text=f" {SECRET}-{lang} ")
                return go(), types.SimpleNamespace(duration=n / 100, language=lang)

        self.mod = types.ModuleType("faster_whisper")
        self.mod.WhisperModel = WhisperModel
        self.mod.download_model = self.download
        audio = types.ModuleType("faster_whisper.audio")
        audio.pad_or_trim = lambda x, n: x
        np = types.ModuleType("numpy")
        np.array_equal = lambda a, b: (a.a, a.b) == (b.a, b.b)
        sys.modules.update({"faster_whisper": self.mod, "faster_whisper.audio": audio, "numpy": np})

    def download(self, name, cache_dir=None, local_files_only=False):
        if local_files_only:
            if name not in self.disk:
                raise FileNotFoundError(name)
            return str(self.disk[name])
        self.asked.append(name)
        self.net(name)
        return str(self.disk[name])

    def put(self, name, skip=()):
        d = Path(tempfile.mkdtemp()) / name
        d.mkdir()
        for f in ("config.json", "model.bin", "tokenizer.json", "preprocessor_config.json"):
            if f not in skip:
                (d / f).write_text("x")
        self.disk[name] = d


def fresh(**env):
    for k in ("WHISPER_MODEL", "WHISPER_THREADS", "HF_HUB_DISABLE_XET"):
        os.environ.pop(k, None)
    os.environ.update({"WHISPER_DIR": tempfile.mkdtemp(), **env})
    import transcribe
    T = importlib.reload(transcribe)
    T._decode = lambda data: data               # «звук» = сколько в нём кадров
    T.MIN_FREE = 0
    T.RETRY = (0.05,)
    return T, Lib()


def hear(T, n=1000, hint="ru"):
    return asyncio.run(T.transcribe(b"x" * n, hint))


def until(f, sec=5):
    end = time.time() + sec
    while time.time() < end:
        if f():
            return True
        time.sleep(0.01)
    return False


def main():
    logs = io.StringIO()
    logging.basicConfig(level=logging.DEBUG, stream=logs, force=True)

    print("1. Настройки")
    T, L = fresh()
    ok(T.MODEL_NAME == "turbo" and T.enabled(), "по умолчанию turbo")
    cpu = os.cpu_count
    os.cpu_count = lambda: 2
    T, L = fresh()
    ok(T.THREADS == 2, "на двух ядрах — 2 потока")
    os.cpu_count = cpu
    T, L = fresh(WHISPER_THREADS="1")
    ok(T.THREADS == 1, "WHISPER_THREADS меняет число потоков")
    T, L = fresh(WHISPER_MODEL="off")
    before = threading.active_count()
    T.start()
    ok(not T.enabled() and hear(T) == "" and threading.active_count() == before and not L.asked, "off: ничего не качает и не считает")

    print("2. Пока turbo качается, работает small")
    T, L = fresh()
    L.put("small")
    gate = threading.Event()

    def slow(name):
        gate.wait(10)
        L.put(name)
    L.net = slow
    t = time.time()
    T.start()
    ok(time.time() - t < 0.5, "запуск не ждёт скачивания")
    ok(os.environ.get("HF_HUB_DISABLE_XET") == "1", "скачивание обычным способом")
    ok(until(lambda: L.asked == ["turbo"]), "turbo качается в фоне")
    ok(SECRET in hear(T) and L.log == ["small"], "расшифровка уже идёт на small")
    gate.set()
    ok(until(lambda: T._name == "turbo"), "скачалась — turbo загружена заранее, без голосового")
    ok(SECRET in hear(T) and L.log == ["small", "turbo"], "дальше работает turbo, второй раз не грузится")
    ok(L.peak == 1 and L.live == 1, f"две модели разом в памяти не были (пик {L.peak})")
    ok("small" in L.disk and L.disk["small"].is_dir(), "small с диска не удалена")
    ok(L.args.get("cpu_threads") == T.THREADS and L.args.get("compute_type") == "int8", "модель получает число потоков и int8")

    print("3. Замена ждёт конца начатой расшифровки")
    T, L = fresh()
    L.put("small")
    hear(T)
    hold, inside, order = threading.Event(), threading.Event(), []
    run = T._run

    def long(data, hint):
        inside.set()
        hold.wait(5)
        r = run(data, hint)
        order.append(T._name)
        return r
    T._run = long
    L.net = L.put
    th = threading.Thread(target=lambda: hear(T))
    th.start()
    inside.wait(5)
    T.start()
    until(lambda: "turbo" in L.disk)
    time.sleep(0.1)
    ok(L.log == ["small"], "пока идёт расшифровка, модель не трогаем")
    hold.set()
    th.join()
    ok(until(lambda: T._name == "turbo") and L.peak == 1, "после неё модель сменилась, снова без двух разом")

    print("4. Скачать не вышло")
    T, L = fresh()
    L.put("small")
    tries = []

    def flaky(name):
        tries.append(name)
        if len(tries) < 3:
            raise ConnectionError("нет сети")
        L.put(name)
    L.net = flaky
    T.start()
    ok(until(lambda: T._name == "turbo") and len(tries) == 3, "обрыв — пробует снова, пока не скачает")
    T, L = fresh()
    L.put("small")
    L.put("turbo", skip=("preprocessor_config.json",))
    ok(SECRET in hear(T) and L.log == ["small"], "скачана не целиком — работает small")
    T, L = fresh()
    L.put("small")
    T.MIN_FREE = 10
    real = T.shutil.disk_usage
    T.shutil.disk_usage = lambda p: namedtuple("U", "total used free")(100, 95, 5)
    ok(T._fetch() is False and not L.asked, "мало места на диске — не качаем, база важнее")
    T.shutil.disk_usage = real
    T, L = fresh()
    L.put("small")
    L.put("turbo")
    L.broken = {"turbo"}
    ok(SECRET in hear(T) and SECRET in hear(T) and L.log == ["small"], "turbo не загрузилась — работает small")
    T, L = fresh()
    L.net = L.put
    build = T._build
    T._build = lambda w: (L.put("small") if w == "small" else None, build(w))[1]
    ok(SECRET in hear(T) and L.log == ["small"], "на диске пусто — первая расшифровка берёт small, она легче")
    T, L = fresh(WHISPER_MODEL="small")
    L.put("small")
    T.start()
    ok(until(lambda: T._name == "small") and not L.asked, "WHISPER_MODEL=small: turbo не качаем")

    print("5. Язык и лишний проход")
    c = T.choose_lang
    ok(c({"ru": .6, "uk": .2}, "uk") == "ru" and c({"ru": .2, "uk": .6}, "ru") == "uk", "уверена — берём её язык")
    ok(c({"ru": .5, "uk": .4}, "uk") == "uk" and c({"ru": .4, "uk": .5}, "ru") == "ru", "сомневается — язык из настроек")
    ok(c({"en": .97, "ru": .02}, "uk") == "uk" and c({}, "ru") == "ru", "похоже на английский — всё равно ru/uk")
    T, L = fresh()
    L.put("turbo")
    L.probs = [("<|en|>", .8), ("<|uk|>", .19), ("<|ru|>", .01)]
    ok(hear(T, 1000).endswith("-uk"), "язык определяется: украинский вместо английского")
    ok(L.encodes == 1, f"короткая запись проходит энкодер один раз ({L.encodes})")
    L.encodes = 0
    L.probs = [("<|en|>", .9)]
    ok(hear(T, 7000, "uk").count("-uk") == 3 and L.encodes == 3, f"длинная — по разу на отрезок ({L.encodes})")
    ok(hear(T, 1000, "de").endswith("-ru"), "чужая подсказка языка — русский")
    m = T._model
    m._seen = (Arr(0, 10), "старое")
    ok(m.encode(Arr(5, 15)) == ("enc", 5, 15) and m._seen is None, "другой отрезок считается заново, запомненное не всплывает")
    m.model.detect_language = lambda out: 1 / 0
    ok(hear(T, 1000, "uk").endswith("-uk"), "определение языка сломалось — берём язык из настроек, текст есть")

    print("6. Прочее")
    ok(asyncio.run(T.transcribe(b"", "ru")) == "", "пустой звук — пустой текст")
    T._be_nice()
    ok(True, "понижение приоритета не падает" + ("" if hasattr(os, "uname") else " (Windows: пропускается)"))
    ok(SECRET not in logs.getvalue() and "transcribed" in logs.getvalue(), "в журнале время и модель, текста нет")

    print("\nИТОГ:", "Проблем не найдено ✅" if not fails else f"Проблем: {len(fails)}")
    for f in fails:
        print(" -", f)
    sys.stdout.flush()
    os._exit(1 if fails else 0)   # фоновые попытки скачать ещё спят, не ждём их


if __name__ == "__main__":
    main()
