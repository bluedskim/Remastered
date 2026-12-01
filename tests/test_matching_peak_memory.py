from __future__ import annotations

import os
import resource
import wave
from pathlib import Path

import numpy as np
import pytest
from scipy import signal

from remastered.master import run_matchering


def _peak_rss_mb() -> float:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    rss = ru.ru_maxrss
    if os.uname().sysname == "Darwin":
        return rss / (1024 * 1024)
    return rss / 1024


def _write_pink(path: Path, sr: int, seconds: float, seed: int) -> None:
    n = int(sr * seconds)
    rng = np.random.default_rng(seed)
    mono = signal.filtfilt(*signal.butter(1, 35.0 / (sr / 2), btype="high"), rng.standard_normal(n))
    mono = (mono / max(float(np.max(np.abs(mono))), 1e-6) * 0.2).astype(np.float32)
    stereo = np.stack([mono, mono], axis=1)
    pcm = (stereo * 32767.0).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "w") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def test_matchering_long_synthetic_peak_memory(tmp_path: Path) -> None:
    """Guard against OOM regressions on multi-minute stereo masters."""
    sr = 48_000
    minutes = 4.0
    tgt = tmp_path / "t.wav"
    ref = tmp_path / "r.wav"
    _write_pink(tgt, sr, minutes, seed=1)
    _write_pink(ref, sr, min(minutes, 2.0), seed=2)
    run_matchering(tgt, ref, tmp_path / "out", low_band_eq=True)
    assert _peak_rss_mb() < 2048.0