from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest
from scipy import signal

from remastered.low_band_eq import (
    DEFAULT_ABSOLUTE_BOOST_CEILING_DB,
    DEFAULT_EXTRA_DB_VS_STOCK,
    LowBandEqConfig,
    cap_low_correction_db,
    stock_db_on_freqs,
    _sub_unity_taper,
)
from remastered.master import run_matchering


def _write_stereo_wav(path: Path, left: np.ndarray, right: np.ndarray, sr: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = np.stack([left, right], axis=1).astype(np.float32)
    frames = np.clip(frames * 0.2, -1.0, 1.0)
    pcm = (frames * 32767.0).astype(np.int16)
    with wave.open(str(path), "w") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _tone(sr: int, secs: float, freq: float, amp: float = 0.3) -> np.ndarray:
    t = np.arange(int(sr * secs), dtype=np.float64) / sr
    return amp * np.sin(2 * np.pi * freq * t)


def _integrated_level_db(mono: np.ndarray, sr: int, band: tuple[float, float]) -> float:
    lo, hi = band
    sos = signal.butter(4, [lo, hi], btype="band", fs=sr, output="sos")
    filtered = signal.sosfiltfilt(sos, mono)
    rms = float(np.sqrt(np.mean(filtered**2)))
    return 20.0 * np.log10(max(rms, 1e-12))


def test_sub_unity_taper_below_10_hz() -> None:
    freqs = np.array([5.0, 9.0, 12.0, 20.0])
    gain = np.array([-6.0, -6.0, -6.0, -6.0])
    out = _sub_unity_taper(freqs, gain)
    assert out[0] == pytest.approx(0.0)
    assert out[1] == pytest.approx(0.0)
    assert out[2] < -1.0


def test_boost_cap_limits_extreme_reference() -> None:
    freqs = np.array([40.0, 80.0])
    low = np.array([26.0, 20.0])
    stock = np.array([1.0, 1.0])
    lb = LowBandEqConfig(
        extra_db_vs_stock=DEFAULT_EXTRA_DB_VS_STOCK,
        absolute_boost_ceiling_db=DEFAULT_ABSOLUTE_BOOST_CEILING_DB,
    )
    stock_db = stock_db_on_freqs(freqs, stock, 44_100)
    capped = cap_low_correction_db(freqs, low, stock_db, lb)
    assert capped[0] <= DEFAULT_ABSOLUTE_BOOST_CEILING_DB + 0.01


def _bass_shelf(signal_in: np.ndarray, sr: int, gain_db: float, f0: float = 40.0) -> np.ndarray:
    w0 = 2 * np.pi * f0 / sr
    alpha = np.sin(w0) / 2 * np.sqrt((10 ** (gain_db / 20) + 1 / 10 ** (gain_db / 20)) * 2)
    cosw = np.cos(w0)
    a0 = (10 ** (gain_db / 40) + 1) + (10 ** (gain_db / 40) - 1) * cosw + 2 * np.sqrt(10 ** (gain_db / 20)) * alpha
    b0 = 10 ** (gain_db / 40) * ((10 ** (gain_db / 40) + 1) - (10 ** (gain_db / 40) - 1) * cosw + 2 * np.sqrt(10 ** (gain_db / 20)) * alpha)
    b1 = 2 * 10 ** (gain_db / 40) * ((10 ** (gain_db / 40) - 1) - (10 ** (gain_db / 40) + 1) * cosw)
    b2 = 10 ** (gain_db / 40) * ((10 ** (gain_db / 40) + 1) - (10 ** (gain_db / 40) - 1) * cosw - 2 * np.sqrt(10 ** (gain_db / 20)) * alpha)
    a1 = -2 * ((10 ** (gain_db / 40) - 1) + (10 ** (gain_db / 40) + 1) * cosw)
    a2 = (10 ** (gain_db / 40) + 1) + (10 ** (gain_db / 40) - 1) * cosw - 2 * np.sqrt(10 ** (gain_db / 20)) * alpha
    sos = np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]])
    return signal.sosfiltfilt(sos, signal_in)


def test_reference_minus_8_db_at_40_hz_followed(tmp_path: Path) -> None:
    sr = 44_100
    secs = 12.0
    rng = np.random.default_rng(11)
    pink = signal.filtfilt(*signal.butter(1, 25.0 / (sr / 2), btype="high"), rng.standard_normal(int(sr * secs)))
    tgt = pink.copy()
    ref = _bass_shelf(pink, sr, gain_db=8.0, f0=55.0)
    target = tmp_path / "t.wav"
    reference = tmp_path / "r.wav"
    _write_stereo_wav(target, tgt, tgt, sr)
    _write_stereo_wav(reference, ref, ref, sr)

    out_low = tmp_path / "low"
    out_off = tmp_path / "off"
    import soundfile as sf

    common = dict(
        stereo_width="preserve",
        keep_source_treble_above_reference_cutoff=False,
    )
    run_matchering(target, reference, out_low, low_band_eq=True, **common)
    run_matchering(target, reference, out_off, low_band_eq=False, **common)

    mastered, _ = sf.read(str(out_low / "mastered_16bit.wav"), always_2d=True)
    stock, _ = sf.read(str(out_off / "mastered_16bit.wav"), always_2d=True)
    ref_audio, _ = sf.read(str(reference), always_2d=True)
    mid_m = 0.5 * (mastered[:, 0] + mastered[:, 1])
    mid_s = 0.5 * (stock[:, 0] + stock[:, 1])
    ref_mid = 0.5 * (ref_audio[:, 0] + ref_audio[:, 1])

    band = (28.0, 55.0)
    err_low = abs(_integrated_level_db(mid_m, sr, band) - _integrated_level_db(ref_mid, sr, band))
    err_stock = abs(_integrated_level_db(mid_s, sr, band) - _integrated_level_db(ref_mid, sr, band))
    assert err_low <= 1.5
    assert err_low < err_stock

    err_high_low = abs(
        _integrated_level_db(mid_m, sr, (800, 1200)) - _integrated_level_db(mid_s, sr, (800, 1200))
    )
    assert err_high_low <= 0.5


def test_spectrum_first_point_not_zero_sentinel() -> None:
    from remastered.web.job_spectrum import curve_from_mono

    sr = 48_000
    n = sr * 3
    rng = np.random.default_rng(1)
    mono = signal.filtfilt(*signal.butter(1, 30.0 / (sr / 2), btype="high"), rng.standard_normal(n))
    curve = curve_from_mono(mono.astype(np.float64), sr)
    assert curve[0] != 0.0
    assert np.isfinite(curve[0])