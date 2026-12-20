from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app import audio
from tests.conftest import ffmpeg_tone

pytestmark = pytest.mark.anyio


def _stream(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)],
        check=True,
        capture_output=True,
    ).stdout
    return json.loads(out)["streams"][0]


def test_ffmpeg_present() -> None:
    assert audio.ffmpeg_available()


async def test_wav_to_opus_and_duration(tmp_path: Path) -> None:
    wav = ffmpeg_tone(tmp_path / "in.wav", 2.0)
    ogg = await audio.to_opus(wav, tmp_path / "out.ogg")
    assert ogg.exists() and ogg.stat().st_size > 0
    stream = _stream(ogg)
    assert stream["codec_name"] == "opus"
    assert int(stream["channels"]) == 1
    assert int(stream["sample_rate"]) == 48000
    assert abs(await audio.probe_duration(wav) - 2.0) < 0.05
    assert abs(await audio.probe_duration(ogg) - 2.0) < 0.1


async def test_normalize_and_clone_wav(tmp_path: Path) -> None:
    src = ffmpeg_tone(tmp_path / "in.wav", 1.0)
    mp3 = await audio.normalize_for_stt(src, tmp_path / "n.mp3")
    s = _stream(mp3)
    assert s["codec_name"] == "mp3" and int(s["sample_rate"]) == 16000
    wav = await audio.to_wav_mono_44k(mp3, tmp_path / "c.wav")
    s = _stream(wav)
    assert s["codec_name"] == "pcm_s16le" and int(s["sample_rate"]) == 44100
    assert int(s["channels"]) == 1


async def test_probe_invalid_file(tmp_path: Path) -> None:
    bad = tmp_path / "bad.ogg"
    bad.write_bytes(b"not audio at all")
    with pytest.raises(audio.AudioError):
        await audio.probe_duration(bad)


def test_safe_unlink_refuses_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    outside = tmp_path / "keep.txt"
    outside.write_text("x")
    inside = root / "x.mp3"
    inside.write_text("x")
    assert audio.safe_unlink(outside, root) is False
    assert outside.exists()
    assert audio.safe_unlink(inside, root) is True
    assert not inside.exists()
