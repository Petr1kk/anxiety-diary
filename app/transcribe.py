"""Расшифровка голосовых в текст — прямо на сервере (Whisper), звук никуда не отправляется.

Размер модели — переменная WHISPER_MODEL в .env:
  turbo — по умолчанию: заметно точнее small, ~1.6 ГБ памяти, на двух ядрах примерно вдвое дольше самой записи
  small — быстрее, но с ошибками, ~1 ГБ памяти
  base  — ещё быстрее и ещё больше ошибок
WHISPER_MODEL=off — выключить расшифровку.
WHISPER_THREADS — сколько ядер занимать (по умолчанию все, но не больше четырёх).

Модели лежат в /models (том docker). Нужная скачивается в фоне при старте (start()); пока её нет или она не скачалась,
работает запасная small, если она уже лежит на диске. Две модели сразу в памяти не держим.

Считает один отдельный поток с пониженным приоритетом: бот и приложение живут в том же процессе и должны отвечать сразу.
Текст расшифровки в журнал не пишем.
"""
import asyncio
import gc
import io
import logging
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

log = logging.getLogger("diary")

MODEL_NAME = os.environ.get("WHISPER_MODEL", "turbo").strip()
FALLBACK = "small"
MODEL_DIR = os.environ.get("WHISPER_DIR", "/models")
MAX_SECONDS = int(os.environ.get("WHISPER_MAX_SEC", "600"))
THREADS = int(os.environ.get("WHISPER_THREADS") or 0) or max(1, min(4, os.cpu_count() or 2))
NICE = 10                       # насколько уступаем процессор остальному приложению (только Linux)
MIN_FREE = 3 * 1024 ** 3        # меньше свободного места — модель не качаем: на том же диске лежит база
RETRY = (60, 300, 1800, 3600)   # паузы между попытками скачать, секунды; дальше — раз в час
LANGS = ("ru", "uk")

_model = None
_name = None                    # какая модель сейчас в памяти
_bad: set[str] = set()          # лежат на диске, но не загрузились
_worker = None


def enabled() -> bool:
    return MODEL_NAME.lower() not in ("", "off", "0", "false", "no")


# ---------------------------------------------------------------- поток

def _be_nice() -> None:
    """Понизить приоритет текущего потока. В Linux приоритет у каждого потока свой, а потоки, которые модель создаёт
    для счёта, получают его от создавшего. На Windows и Mac ничего не делаем: там это касалось бы всего приложения."""
    try:
        if os.uname().sysname == "Linux":
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), NICE)
    except (AttributeError, OSError):
        pass


def _pool() -> ThreadPoolExecutor:
    """Один поток на всё, что связано с моделью: загрузка, замена и сама расшифровка идут строго по очереди."""
    global _worker
    if _worker is None:
        _worker = ThreadPoolExecutor(1, thread_name_prefix="whisper", initializer=_be_nice)
    return _worker


# ---------------------------------------------------------------- модель

def _local(name: str) -> str | None:
    """Папка модели, если она скачана целиком. В сеть не ходит."""
    from faster_whisper import download_model
    try:
        path = Path(download_model(name, cache_dir=MODEL_DIR, local_files_only=True))
    except Exception:
        return None
    need = ["config.json", "model.bin", "tokenizer.json"]
    if "turbo" in name or "large-v3" in name:   # без этого файла звук готовится неправильно
        need.append("preprocessor_config.json")
    return str(path) if all((path / f).is_file() for f in need) else None


def _build(where: str):
    """Модель, которая выбирает только между русским и украинским и не делает двойной работы.

    Библиотека прогоняет начало записи через энкодер (самая долгая часть) дважды: сначала чтобы узнать язык, потом чтобы
    расшифровать. Здесь оба раза берётся один и тот же отрезок, и второй раз отдаётся готовый результат."""
    import numpy as np
    from faster_whisper import WhisperModel
    from faster_whisper.audio import pad_or_trim

    class Model(WhisperModel):
        hint = "ru"
        _seen = None   # (отрезок, результат энкодера)

        def detect_language(self, audio=None, features=None, **kw):
            lang, prob, probs = self.hint, 0.0, []
            try:
                width = self.feature_extractor.nb_max_frames
                part = pad_or_trim(features[..., :max(0, min(width, features.shape[-1] - 1))], width)
                out = self.encode(part)
                self._seen = (part, out)
                probs = [(token[2:-2], p) for token, p in self.model.detect_language(out)[0]]
                lang = choose_lang(dict(probs), self.hint)
                prob = dict(probs).get(lang, 0.0)
            except Exception as e:
                log.warning("language detection failed: %s", type(e).__name__)
            return lang, prob, probs

        def encode(self, features):
            seen, self._seen = self._seen, None
            if seen is not None and np.array_equal(seen[0], features):
                return seen[1]
            return super().encode(features)

    return Model(where, device="cpu", compute_type="int8", download_root=MODEL_DIR, cpu_threads=THREADS)


def _unload() -> None:
    global _model, _name
    _model = _name = None
    gc.collect()


def _load():
    """Модель для расшифровки. Как только нужная скачана, она заменяет запасную: сначала выгружаем, потом загружаем."""
    global _model, _name
    if _name == MODEL_NAME:
        return _model
    for name in dict.fromkeys((MODEL_NAME, FALLBACK)):
        if name in _bad:
            continue
        if _name == name:
            return _model
        where = _local(name)
        if not where:
            continue
        _unload()
        log.info("loading whisper model %s, threads %d", name, THREADS)
        try:
            _model = _build(where)
        except Exception:
            log.exception("whisper model %s did not load", name)
            _bad.add(name)
            continue
        _name = name
        return _model
    # на диске нет ничего пригодного: запасная втрое меньше, её и дождёмся
    log.info("downloading whisper model %s", FALLBACK)
    _unload()
    _model = _build(FALLBACK)
    _name = FALLBACK
    return _model


def _fetch() -> bool:
    """Скачать нужную модель, если её ещё нет. False — не вышло, попробуем позже."""
    if _local(MODEL_NAME):
        return True
    folder = Path(MODEL_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(folder).free
    if free < MIN_FREE:
        log.warning("whisper model %s not downloaded: only %d MB free on disk", MODEL_NAME, free // 1024 ** 2)
        return False
    from faster_whisper import download_model
    log.info("downloading whisper model %s in background", MODEL_NAME)
    download_model(MODEL_NAME, cache_dir=MODEL_DIR)
    return _local(MODEL_NAME) is not None


def _prepare() -> None:
    _be_nice()
    for n in range(10 ** 6):
        try:
            if _fetch():
                break
        except Exception as e:
            log.warning("whisper model %s not downloaded: %s", MODEL_NAME, type(e).__name__)
        time.sleep(RETRY[min(n, len(RETRY) - 1)])
    try:
        _pool().submit(_load).result()
    except Exception:
        log.exception("whisper model did not load")


def start() -> None:
    """При старте приложения: в фоне скачать модель и заранее загрузить её. Запуск не задерживает."""
    if enabled():
        # скачивание через Xet зависает на полпути без ошибки, обычное — нет
        os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
        threading.Thread(target=_prepare, name="whisper-download", daemon=True).start()


# ---------------------------------------------------------------- расшифровка

def choose_lang(probs: dict, hint: str) -> str:
    """Русский или украинский — выбираем только из этих двух (иначе короткие фразы принимает за английский).
    Если модель сомневается, берём язык, выбранный в приложении."""
    ru, uk = probs.get("ru", 0.0), probs.get("uk", 0.0)
    if max(ru, uk) < 0.05 or abs(ru - uk) < 0.15:
        return hint
    return "uk" if uk > ru else "ru"


def _decode(data: bytes):
    """Любой звук (ogg/opus из Telegram, webm из приложения, m4a) → моно 16 кГц float32."""
    import av
    import numpy as np
    chunks = []
    with av.open(io.BytesIO(data)) as box:
        stream = next(s for s in box.streams if s.type == "audio")
        rs = av.AudioResampler(format="s16", layout="mono", rate=16000)
        for frame in box.decode(stream):
            for f in rs.resample(frame):
                chunks.append(f.to_ndarray().reshape(-1))
        for f in rs.resample(None):
            chunks.append(f.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    audio = np.concatenate(chunks).astype(np.float32) / 32768.0
    return audio[: MAX_SECONDS * 16000]


def _run(data: bytes, hint: str = "ru") -> str:
    audio = _decode(data)
    if not len(audio):
        return ""
    model = _load()
    model.hint = hint
    t = time.monotonic()
    # language=None: язык выберет detect_language из _build
    segments, info = model.transcribe(audio, language=None, beam_size=3, vad_filter=True,
                                      condition_on_previous_text=False)
    parts = [seg.text.strip() for seg in segments]
    text = " ".join(p for p in parts if p).strip()
    log.info("transcribed %.0fs audio in %.0fs, model=%s, lang=%s", info.duration, time.monotonic() - t, _name, info.language)
    return text


async def transcribe(data: bytes, hint: str = "ru") -> str:
    """Текст голосового или пустая строка, если не получилось. hint — язык пользователя (ru/uk)."""
    if not enabled() or not data:
        return ""
    try:
        return await asyncio.get_running_loop().run_in_executor(_pool(), _run, data, hint if hint in LANGS else "ru")
    except Exception:
        log.exception("transcribe failed")
        return ""


def label(dur: int | float | None = None) -> str:
    """Пометка, что текст — расшифровка голосового."""
    if dur:
        d = int(dur)
        return f"🎤 Расшифровка голосового ({d // 60}:{d % 60:02d})"
    return "🎤 Расшифровка голосового"
