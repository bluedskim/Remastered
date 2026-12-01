from __future__ import annotations

import struct
import wave
from pathlib import Path

import pytest
from starlette.requests import Request


@pytest.fixture
def i18n_jinja_env():
    from remastered.web.app import templates

    return templates.env


@pytest.fixture(autouse=True)
def _pin_test_locale_to_english(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    if request.node.get_closest_marker("locale"):
        yield
        return

    from remastered.web.locale import DEFAULT_LOCALE, LOCALE_COOKIE, SUPPORTED_LOCALES

    def pinned_resolve_locale(req: Request) -> str:
        raw = req.cookies.get(LOCALE_COOKIE)
        if raw in SUPPORTED_LOCALES:
            return raw
        return DEFAULT_LOCALE

    monkeypatch.setattr(
        "remastered.web.locale.resolve_locale",
        pinned_resolve_locale,
    )
    monkeypatch.setattr(
        "remastered.web.locale_middleware.resolve_locale",
        pinned_resolve_locale,
    )
    yield


def write_sine_wav(path: Path, freq: float, duration: float = 3.0, sr: int = 44100) -> None:
    import math

    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(sr * duration)
    with wave.open(str(path), "w") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        for i in range(n):
            t = i / sr
            sample = int(0.25 * 32767 * math.sin(2 * math.pi * freq * t))
            wf.writeframes(struct.pack("<hh", sample, sample))


@pytest.fixture
def tone_pair(tmp_path: Path) -> tuple[Path, Path]:
    target = tmp_path / "target.wav"
    reference = tmp_path / "reference.wav"
    write_sine_wav(target, 440.0)
    write_sine_wav(reference, 880.0, duration=2.0)
    return target, reference
