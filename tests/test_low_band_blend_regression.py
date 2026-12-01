"""Regression: blend + Welch must match trial algorithm in the 90–160 Hz region."""

from __future__ import annotations

import numpy as np
from scipy import signal

from remastered.low_band_eq import (
    BLEND_HI_HZ,
    FIR_TAPS,
    LowBandEqConfig,
    _blend_weight,
    _combined_matching_linear,
    _smooth_log_gaussian,
    _sub_unity_taper,
    _welch_psd_db,
    cap_low_correction_db,
    stock_db_on_freqs,
    trial_combined_gain_db,
)


def _legacy_linear_blend_db_on_grid(
    freqs_hz: np.ndarray,
    low_gain_db: np.ndarray,
    stock_linear: np.ndarray,
    sample_rate: int,
    lb: LowBandEqConfig,
) -> tuple[np.ndarray, np.ndarray]:
    """Pre-fix: capped low then linear (not dB) raised-cosine on the FIR grid."""
    stock_on = stock_db_on_freqs(freqs_hz, stock_linear, sample_rate)
    capped = cap_low_correction_db(freqs_hz, low_gain_db, stock_on, lb)
    n_bins = FIR_TAPS // 2 + 1
    grid = sample_rate * 0.5 * np.linspace(0, 1, n_bins)
    grid_stock = sample_rate * 0.5 * np.linspace(0, 1, len(stock_linear))
    stock_coarse = 20.0 * np.log10(np.maximum(stock_linear, 1e-12))
    stock_full = np.interp(
        grid,
        grid_stock,
        stock_coarse,
        left=float(stock_coarse[min(1, len(stock_coarse) - 1)]),
        right=float(stock_coarse[-1]),
    )
    low_on = np.interp(grid, freqs_hz, capped, left=0.0, right=0.0)
    out = np.empty_like(grid)
    for i, f in enumerate(grid):
        w = _blend_weight(float(f))
        low_lin = 10.0 ** (low_on[i] / 20.0)
        stock_lin = 10.0 ** (stock_full[i] / 20.0)
        blend_lin = w * low_lin + (1.0 - w) * stock_lin
        out[i] = 20.0 * np.log10(max(blend_lin, 1e-12))
    return grid, out


def _chunked_welch_mag_only(mono: np.ndarray, sample_rate: int) -> tuple[np.ndarray, np.ndarray]:
    nperseg = 32_768 if len(mono) >= 32_768 else max(256, len(mono) // 2) | 1
    step = nperseg
    acc = None
    count = 0
    freqs_out = None
    for start in range(0, len(mono), step):
        seg = mono[start : start + nperseg]
        if len(seg) < nperseg:
            seg = np.pad(seg, (0, nperseg - len(seg)))
        freqs, psd = signal.welch(
            seg,
            fs=sample_rate,
            nperseg=nperseg,
            noverlap=nperseg // 2,
            window="hann",
            scaling="density",
        )
        mag = np.sqrt(np.maximum(psd, 0.0))
        if acc is None:
            acc = mag
            freqs_out = freqs
        else:
            acc = acc + mag
        count += 1
    assert freqs_out is not None and acc is not None
    return freqs_out, 20.0 * np.log10(np.maximum(acc / count, 1e-20))


def _chunked_welch_pair(
    target: np.ndarray,
    reference: np.ndarray,
    sample_rate: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Pre-fix disjoint chunk average (regression reference)."""
    nperseg = 32_768 if len(target) >= 32_768 else max(256, len(target) // 2) | 1
    step = nperseg

    def one(mono: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        acc = None
        count = 0
        freqs_out = None
        for start in range(0, len(mono), step):
            seg = mono[start : start + nperseg]
            if len(seg) < nperseg:
                seg = np.pad(seg, (0, nperseg - len(seg)))
            freqs, psd = signal.welch(
                seg,
                fs=sample_rate,
                nperseg=nperseg,
                noverlap=nperseg // 2,
                window="hann",
                scaling="density",
            )
            mag = np.sqrt(np.maximum(psd, 0.0))
            if acc is None:
                acc = mag
                freqs_out = freqs
            else:
                acc = acc + mag
            count += 1
        assert freqs_out is not None and acc is not None
        return freqs_out, 20.0 * np.log10(np.maximum(acc / count, 1e-20))

    ft, dt = one(target)
    fr, dr = one(reference)
    if not np.allclose(ft, fr):
        dr = np.interp(ft, fr, dr, left=dr[0], right=dr[-1])
    diff = _smooth_log_gaussian(ft, dr - dt)
    return ft, _sub_unity_taper(ft, diff)


def test_disjoint_chunk_welch_underestimates_segments_vs_scipy() -> None:
    """PR113 bug: non-overlapping nperseg blocks skip most of the file vs scipy.welch."""
    sr = 44_100
    n = sr * 120
    rng = np.random.default_rng(9)
    mono = rng.standard_normal(n)
    freqs, db_whole = _welch_psd_db(mono, sr)
    freqs_c, db_chunk = _chunked_welch_mag_only(mono, sr)
    # disjoint path averages ~n/nperseg one-segment estimates; scipy uses ~2× more overlap.
    nperseg = 32_768
    expected_scipy_segments = max(1, (n - nperseg // 2) // (nperseg - nperseg // 2))
    expected_chunk_segments = max(1, n // nperseg)
    assert expected_scipy_segments >= expected_chunk_segments * 1.5
    i80 = int(np.argmin(np.abs(freqs - 80.0)))
    ic80 = int(np.argmin(np.abs(freqs_c - 80.0)))
    assert abs(db_whole[i80] - db_chunk[ic80]) > 0.15


def test_production_combined_matches_trial_in_blend_band() -> None:
    """_combined_matching_linear matches trial_combined_gain_db within 0.3 dB (20–200 Hz)."""
    sr = 44_100
    stock_linear = np.geomspace(0.85, 1.15, 2049)
    freqs_welch = np.linspace(1.0, sr * 0.5, 16_384)
    stock_on = stock_db_on_freqs(freqs_welch, stock_linear, sr)
    low_raw = stock_on + 2.0 * np.sin(np.linspace(0, 12, len(freqs_welch)))
    low_raw += 3.5 * np.exp(-((np.log10(freqs_welch + 1) - np.log10(48)) ** 2) / 0.018)
    low_raw += 1.0 * np.exp(-((np.log10(freqs_welch + 1) - np.log10(95)) ** 2) / 0.03)

    lb = LowBandEqConfig(enabled=True, extra_db_vs_stock=30.0, absolute_boost_ceiling_db=30.0)
    trial = trial_combined_gain_db(freqs_welch, low_raw, stock_on, apply_caps=None)
    prod_lin = _combined_matching_linear(freqs_welch, low_raw, stock_linear, sr, lb)
    grid = sr * 0.5 * np.linspace(0, 1, len(prod_lin))
    prod_db = 20.0 * np.log10(np.maximum(prod_lin, 1e-12))

    for hz in [25.0, 40.0, 63.0, 80.0, 100.0, 125.0, 160.0, 400.0]:
        i = int(np.argmin(np.abs(freqs_welch - hz)))
        j = int(np.argmin(np.abs(grid - hz)))
        if hz <= 200:
            assert abs(prod_db[j] - trial[i]) <= 0.3, hz
        if hz >= BLEND_HI_HZ:
            assert abs(prod_db[j] - stock_on[i]) <= 0.05


def test_db_domain_blend_differs_from_linear_gain_blend_at_100hz() -> None:
    """Trial interpolates corrections in dB; linear gain blend biases the crossover."""
    w = _blend_weight(100.0)
    low_db_val = 0.0
    stock_db_val = -5.0
    trial_db = w * low_db_val + (1.0 - w) * stock_db_val
    linear_db = 20.0 * np.log10(
        w * 10 ** (low_db_val / 20.0) + (1.0 - w) * 10 ** (stock_db_val / 20.0)
    )
    assert abs(linear_db - trial_db) >= 0.05