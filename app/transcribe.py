"""Расшифровка голосовых в текст — прямо на сервере (Whisper), звук никуда не отправляется.

Модель скачивается один раз при первой расшифровке и хранится в /models (том docker).
Размер модели — переменная WHISPER_MODEL в .env:
  tiny  — очень быстро, но с ошибками
  base  — быстро, терпимо
  small — по умолчанию: хорошо понимает русский и украинский, ~1 ГБ памяти
  medium — точнее, но медленно и ~2.5 ГБ памяти
WHISPER_MODEL=off — выключить расшифровку.
"""
import asyncio
import io
import logging
import os
import threading

log = logging.getLogger("diary")

MODEL_NAME = os.environ.get("WHISPER_MODEL", "small").strip()
MODEL_DIR = os.environ.get("WHISPER_DIR", "/models")
MAX_SECONDS = int(os.environ.get("WHISPER_MAX_SEC", "600"))

_model = None
_lock = threading.Lock()      # одна расшифровка за раз — чтобы не забить слабый сервер


def enabled() -> bool:
    return MODEL_NAME.lower() not in ("", "off", "0", "false", "no")


def _load():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        log.info("loading whisper model %s", MODEL_NAME)
        _model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8", download_root=MODEL_DIR,
                              cpu_threads=max(1, (os.cpu_count() or 2) - 1))
    return _model


LANGS = ("ru", "uk")


def _pick_lang(model, audio, hint: str) -> str:
    """Русский или украинский — выбираем только из этих двух (иначе короткие фразы принимает за английский).
    Если модель сомневается, берём язык, выбранный в приложении."""
    try:
        _, _, probs = model.detect_language(audio=audio, vad_filter=True)
        p = dict(probs)
        ru, uk = p.get("ru", 0.0), p.get("uk", 0.0)
        if max(ru, uk) < 0.05 or abs(ru - uk) < 0.15:
            return hint
        return "uk" if uk > ru else "ru"
    except Exception:
        return hint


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
    with _lock:
        audio = _decode(data)
        if not len(audio):
            return ""
        model = _load()
        lang = _pick_lang(model, audio, hint)
        segments, info = model.transcribe(audio, language=lang, beam_size=3, vad_filter=True,
                                          condition_on_previous_text=False)
        parts = []
        for seg in segments:
            parts.append(seg.text.strip())
        text = " ".join(p for p in parts if p).strip()
        log.info("transcribed %.0fs audio, lang=%s", info.duration, info.language)
        return text


async def transcribe(data: bytes, hint: str = "ru") -> str:
    """Текст голосового или пустая строка, если не получилось. hint — язык пользователя (ru/uk)."""
    if not enabled() or not data:
        return ""
    try:
        return await asyncio.to_thread(_run, data, hint if hint in LANGS else "ru")
    except Exception:
        log.exception("transcribe failed")
        return ""


def label(dur: int | float | None = None) -> str:
    """Пометка, что текст — расшифровка голосового."""
    if dur:
        d = int(dur)
        return f"🎤 Расшифровка голосового ({d // 60}:{d % 60:02d})"
    return "🎤 Расшифровка голосового"
