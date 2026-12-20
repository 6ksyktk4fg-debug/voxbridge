"""Outils FFmpeg/FFprobe (sous-processus asynchrones, aucun chargement en mémoire)."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from pathlib import Path

log = logging.getLogger(__name__)

FFMPEG_TIMEOUT_S = 120


class AudioError(Exception):
    """Fichier audio illisible ou conversion impossible."""


def ffmpeg_available() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


async def _run(*args: str, timeout: float = FFMPEG_TIMEOUT_S) -> bytes:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
    except FileNotFoundError as exc:
        raise AudioError(f"{args[0]} introuvable") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError as exc:
        proc.kill()
        raise AudioError(f"{args[0]} : délai dépassé") from exc
    if proc.returncode != 0:
        log.warning(
            "%s a échoué (%s) : %s", args[0], proc.returncode, err[-500:].decode(errors="replace")
        )
        raise AudioError(f"{args[0]} a échoué")
    return out


async def probe_duration(path: Path) -> float:
    """Durée en secondes mesurée par FFprobe."""
    out = await _run(
        "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)
    )
    try:
        return round(float(json.loads(out)["format"]["duration"]), 2)
    except (KeyError, ValueError, TypeError) as exc:
        raise AudioError("durée illisible") from exc


async def normalize_for_stt(src: Path, dst: Path) -> Path:
    """Toute entrée (ogg/opus, webm, m4a, wav…) -> MP3 mono 16 kHz, compact et universel."""
    await _run(
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "48k", str(dst),
    )  # fmt: skip
    return dst


async def to_opus(src: Path, dst: Path) -> Path:
    """MP3 -> vocal Telegram OGG/Opus."""
    await _run(
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
        "-vn", "-c:a", "libopus", "-b:a", "48k", "-ar", "48000", "-ac", "1", str(dst),
    )  # fmt: skip
    return dst


async def to_wav_mono_44k(src: Path, dst: Path) -> Path:
    """Échantillon de clonage -> WAV PCM mono 44,1 kHz."""
    await _run(
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
        "-vn", "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le", str(dst),
    )  # fmt: skip
    return dst


async def change_tempo(src: Path, dst: Path, factor: float) -> Path:
    """Ralentit/accélère sans changer la hauteur (atempo), réencodage MP3 128 kb/s."""
    if not 0.5 <= factor <= 2.0:
        raise AudioError("facteur atempo hors bornes (0.5-2.0)")
    await _run(
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
        "-vn", "-filter:a", f"atempo={factor:.3f}", "-c:a", "libmp3lame", "-b:a", "128k",
        "-ar", "44100", str(dst),
    )  # fmt: skip
    return dst


def safe_unlink(path: Path | str | None, root: Path) -> bool:
    """Supprime un fichier uniquement s'il se trouve sous `root` (jamais hors de DATA_DIR)."""
    if not path:
        return False
    p = Path(path).resolve()
    try:
        p.relative_to(root.resolve())
    except ValueError:
        log.error("Suppression refusée hors de DATA_DIR : %s", p)
        return False
    try:
        p.unlink(missing_ok=True)
        return True
    except OSError:
        log.exception("Suppression impossible : %s", p)
        return False
