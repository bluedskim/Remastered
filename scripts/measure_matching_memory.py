#!/usr/bin/env python3
"""Report peak RSS for long synthetic mastering (8 min stereo @ 48 kHz)."""

from __future__ import annotations

import os
import resource
import tempfile
import time
import wave
from pathlib import Path

import numpy as np
from scipy import signal


def peak_rss_mb() -> float:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    rss = ru.ru_maxrss
    if os.uname().sysname == "Darwin":
        return rss / (1024 * 1024)
    return rss / 1024


def write_noise_wav(path: Path, sr: int, seconds: float) -> None:
    n = int(sr * seconds)
    rng = np.random.default_rng(0)
    mono = signal.filtfilt(*signal.butter(1, 40.0 / (sr / 2), btype="high"), rng.standard_normal(n))
    mono = (mono / max(np.max(np.abs(mono)), 1e-6) * 0.2).astype(np.float32)
    stereo = np.stack([mono, mono], axis=1)
    pcm = (stereo * 32767.0).astype(np.int16)
    with wave.open(str(path), "w") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def main() -> None:
    from remastered.master import run_matchering

    sr = 48_000
    minutes = 8.0
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        tgt = td_path / "target.wav"
        ref = td_path / "reference.wav"
        out = td_path / "out"
        write_noise_wav(tgt, sr, minutes)
        rng = np.random.default_rng(99)
        n_ref = int(sr * min(minutes, 60.0))
        mono = signal.filtfilt(
            *signal.butter(1, 40.0 / (sr / 2), btype="high"),
            rng.standard_normal(n_ref),
        )
        mono = (mono / max(np.max(np.abs(mono)), 1e-6) * 0.2).astype(np.float32)
        stereo = np.stack([mono, mono], axis=1)
        pcm = (stereo * 32767.0).astype(np.int16)
        with wave.open(str(ref), "w") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
        t0 = time.perf_counter()
        run_matchering(tgt, ref, out, low_band_eq=True)
        elapsed = time.perf_counter() - t0
    print(f"synthetic_duration_min={minutes}")
    print(f"peak_rss_mb={peak_rss_mb():.1f}")
    print(f"processing_seconds={elapsed:.1f}")


if __name__ == "__main__":
    main()