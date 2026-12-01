"""Whole-file Welch low-band matching EQ blended with stock matchering FIR."""

from __future__ import annotations

import gc
import logging
from dataclasses import dataclass

import numpy as np
from scipy import signal

from remastered.treble_cutoff import TrebleHoldPlan, apply_gain_hold_above_cutoff

logger = logging.getLogger(__name__)

WELCH_NPERSEG = 32_768
FIR_TAPS = 32_768
BLEND_LO_HZ = 90.0
BLEND_HI_HZ = 160.0
SUB_UNITY_LO_HZ = 10.0
SUB_UNITY_HI_HZ = 16.0
DEFAULT_EXTRA_DB_VS_STOCK = 6.0
DEFAULT_ABSOLUTE_BOOST_CEILING_DB = 12.0
_SIXTH_OCT_SIGMA = 1.0 / 12.0  # ~1/6-octave smooth via log-Gaussian
_CONV_BLOCK = 262_144


@dataclass(frozen=True)
class LowBandEqConfig:
    enabled: bool = True
    extra_db_vs_stock: float = DEFAULT_EXTRA_DB_VS_STOCK
    absolute_boost_ceiling_db: float = DEFAULT_ABSOLUTE_BOOST_CEILING_DB


def _welch_psd_db(mono: np.ndarray, sample_rate: int) -> tuple[np.ndarray, np.ndarray]:
    """Whole-file Welch PSD (matches scipy across all overlapping segments)."""
    mono = np.asarray(mono, dtype=np.float64, order="C")
    n = len(mono)
    nperseg = WELCH_NPERSEG if n >= WELCH_NPERSEG else max(256, n // 2) | 1
    if n < 32:
        freqs = np.fft.rfftfreq(max(n, 4), 1.0 / sample_rate)
        return freqs, np.zeros_like(freqs)
    freqs, psd = signal.welch(
        mono,
        fs=sample_rate,
        nperseg=nperseg,
        noverlap=nperseg // 2,
        window="hann",
        scaling="density",
        average="mean",
    )
    mag = np.sqrt(np.maximum(psd, 0.0))
    return freqs, 20.0 * np.log10(np.maximum(mag, 1e-20))


def _smooth_log_gaussian(
    freqs_hz: np.ndarray, values_db: np.ndarray, *, sigma_oct: float = _SIXTH_OCT_SIGMA
) -> np.ndarray:
    if len(freqs_hz) < 3:
        return values_db.copy()
    f0 = float(freqs_hz[1]) if freqs_hz[0] <= 0 else float(freqs_hz[0])
    f_safe = np.maximum(freqs_hz, f0)
    log_f = np.log10(f_safe)
    out = np.empty_like(values_db)
    log_span = max(float(log_f[-1] - log_f[0]), 1e-6)
    half_window = max(3, int(len(freqs_hz) * sigma_oct / log_span * 6))
    half_window = min(half_window, len(freqs_hz))
    for i in range(len(freqs_hz)):
        lo = max(0, i - half_window)
        hi = min(len(freqs_hz), i + half_window + 1)
        sl_f = log_f[lo:hi]
        sl_v = values_db[lo:hi]
        d_oct = (sl_f - log_f[i]) / np.log10(2.0)
        w = np.exp(-0.5 * (d_oct / sigma_oct) ** 2)
        w_sum = float(np.sum(w))
        if w_sum < 1e-12:
            out[i] = values_db[i]
        else:
            out[i] = float(np.sum(w * sl_v) / w_sum)
    return out


def _sub_unity_taper(freqs_hz: np.ndarray, gain_db: np.ndarray) -> np.ndarray:
    out = gain_db.copy()
    for i, f in enumerate(freqs_hz):
        if f <= SUB_UNITY_LO_HZ:
            out[i] = 0.0
        elif f < SUB_UNITY_HI_HZ:
            t = (f - SUB_UNITY_LO_HZ) / (SUB_UNITY_HI_HZ - SUB_UNITY_LO_HZ)
            out[i] = gain_db[i] * t
    return out


def _blend_weight(freq_hz: float) -> float:
    """1 = low-band only, 0 = stock only (raised cosine 90–160 Hz)."""
    if freq_hz >= BLEND_HI_HZ:
        return 0.0
    if freq_hz <= BLEND_LO_HZ:
        return 1.0
    t = (freq_hz - BLEND_LO_HZ) / (BLEND_HI_HZ - BLEND_LO_HZ)
    return 0.5 + 0.5 * np.cos(np.pi * t)


def _low_band_gain_db(
    target_mid: np.ndarray,
    reference_mid: np.ndarray,
    sample_rate: int,
    lb: LowBandEqConfig,
) -> tuple[np.ndarray, np.ndarray]:
    freqs_t, db_t = _welch_psd_db(target_mid, sample_rate)
    freqs_r, db_r = _welch_psd_db(reference_mid, sample_rate)
    if len(freqs_r) != len(freqs_t) or not np.allclose(freqs_r, freqs_t):
        db_r = np.interp(freqs_t, freqs_r, db_r, left=db_r[0], right=db_r[-1])
    diff_db = _smooth_log_gaussian(freqs_t, db_r - db_t)
    diff_db = _sub_unity_taper(freqs_t, diff_db)
    del target_mid, freqs_r, db_t, db_r
    gc.collect()
    return freqs_t, diff_db


def _stock_matching_linear(
    target_loudest: np.ndarray,
    reference_loudest: np.ndarray,
    config,
    plan: TrebleHoldPlan | None,
) -> np.ndarray:
    from matchering.stage_helpers.match_frequencies import (  # noqa: PLC0415
        __smooth_exponentially,
    )
    from matchering.stage_helpers.match_frequencies import __average_fft as _avg_fft

    fft_size = config.fft_size
    sr = config.internal_sample_rate
    target_avg = _avg_fft(target_loudest, sr, fft_size)
    ref_avg = _avg_fft(reference_loudest, sr, fft_size)
    np.maximum(config.min_value, target_avg, out=target_avg)
    matching = ref_avg / target_avg
    matching_f = __smooth_exponentially(matching, config)
    if plan is not None:
        grid_linear = sr * 0.5 * np.linspace(0, 1, fft_size // 2 + 1)
        matching_f = apply_gain_hold_above_cutoff(grid_linear, matching_f, plan)
    return matching_f


def stock_db_on_freqs(
    freqs_hz: np.ndarray,
    stock_linear: np.ndarray,
    sample_rate: int,
) -> np.ndarray:
    grid = sample_rate * 0.5 * np.linspace(0, 1, len(stock_linear))
    stock_db = 20.0 * np.log10(np.maximum(stock_linear, 1e-12))
    return np.interp(
        freqs_hz,
        grid,
        stock_db,
        left=float(stock_db[min(1, len(stock_db) - 1)]),
        right=float(stock_db[-1]),
    )


def cap_low_correction_db(
    freqs_hz: np.ndarray,
    low_db: np.ndarray,
    stock_db_at_freqs: np.ndarray,
    lb: LowBandEqConfig,
) -> np.ndarray:
    """Limit low-band correction vs stock (per freq) and absolute boost ceiling."""
    extra = lb.extra_db_vs_stock
    boost_cap = lb.absolute_boost_ceiling_db
    out = np.empty_like(low_db)
    for i, f in enumerate(freqs_hz):
        if f <= 0:
            out[i] = 0.0
            continue
        s_db = float(stock_db_at_freqs[i])
        want = float(low_db[i])
        delta = float(np.clip(want - s_db, -extra, extra))
        clamped = s_db + delta
        if clamped > boost_cap:
            clamped = boost_cap
        out[i] = clamped
    return out


def trial_combined_gain_db(
    freqs_hz: np.ndarray,
    low_db: np.ndarray,
    stock_db_at_freqs: np.ndarray,
    *,
    apply_caps: LowBandEqConfig | None,
) -> np.ndarray:
    """Reference trial spectrum: cap low vs stock, raised-cosine blend in dB."""
    if apply_caps is not None:
        low_use = cap_low_correction_db(freqs_hz, low_db, stock_db_at_freqs, apply_caps)
    else:
        low_use = low_db
    out = np.empty_like(low_use)
    for i, f in enumerate(freqs_hz):
        w = _blend_weight(float(f))
        stock_db = float(stock_db_at_freqs[i])
        if f >= BLEND_HI_HZ:
            out[i] = stock_db
        elif f <= BLEND_LO_HZ:
            out[i] = float(low_use[i])
        else:
            out[i] = w * float(low_use[i]) + (1.0 - w) * stock_db
    return out


def _combined_matching_linear(
    freqs_hz: np.ndarray,
    low_gain_db: np.ndarray,
    stock_linear: np.ndarray,
    sample_rate: int,
    lb: LowBandEqConfig,
) -> np.ndarray:
    n_bins = FIR_TAPS // 2 + 1
    grid = sample_rate * 0.5 * np.linspace(0, 1, n_bins)
    grid_stock = sample_rate * 0.5 * np.linspace(0, 1, len(stock_linear))
    stock_db_coarse = 20.0 * np.log10(np.maximum(stock_linear, 1e-12))
    stock_full = np.interp(
        grid,
        grid_stock,
        stock_db_coarse,
        left=float(stock_db_coarse[min(1, len(stock_db_coarse) - 1)]),
        right=float(stock_db_coarse[-1]),
    )
    stock_on_welch = stock_db_on_freqs(freqs_hz, stock_linear, sample_rate)
    combined_on_welch = trial_combined_gain_db(
        freqs_hz,
        low_gain_db,
        stock_on_welch,
        apply_caps=lb,
    )
    combined_db = np.interp(
        grid,
        freqs_hz,
        combined_on_welch,
        left=float(combined_on_welch[0]) if len(combined_on_welch) else 0.0,
        right=stock_full[-1],
    )
    above = grid >= BLEND_HI_HZ
    combined_db[above] = stock_full[above]
    return 10.0 ** (combined_db / 20.0)


def _fir_from_matching_linear(matching_linear: np.ndarray) -> np.ndarray:
    spec = np.asarray(matching_linear, dtype=np.float64)
    if len(spec) != FIR_TAPS // 2 + 1:
        raise ValueError("unexpected spectrum length for FIR")
    fir = np.fft.irfft(spec, n=FIR_TAPS)
    fir = np.fft.ifftshift(fir) * signal.windows.hann(FIR_TAPS)
    return fir.astype(np.float32, copy=False)


def chunked_fft_convolve_mono(signal_in: np.ndarray, fir: np.ndarray) -> np.ndarray:
    """Overlap-add convolution capped for long masters."""
    x = np.asarray(signal_in, dtype=np.float64, order="C")
    h = np.asarray(fir, dtype=np.float64, order="C")
    n = len(x)
    h_len = len(h)
    if n * h_len < 50_000_000:
        return signal.fftconvolve(x, h, mode="same")
    block = _CONV_BLOCK
    out = np.zeros(n + h_len - 1, dtype=np.float64)
    for start in range(0, n, block):
        seg = x[start : start + block]
        part = signal.fftconvolve(seg, h, mode="full")
        out[start : start + len(part)] += part
    start = (h_len - 1) // 2
    return out[start : start + n]


def match_frequencies_with_low_band(
    target_mid: np.ndarray,
    target_side: np.ndarray,
    target_mid_loudest: np.ndarray,
    reference_mid_loudest: np.ndarray,
    target_side_loudest: np.ndarray,
    reference_side_loudest: np.ndarray,
    target_mid_level_matched: np.ndarray,
    reference_mid: np.ndarray,
    config,
    *,
    treble_plan: TrebleHoldPlan | None,
    lb: LowBandEqConfig | None,
) -> tuple[np.ndarray, np.ndarray]:
    """Stock or treble-hold spectral match with optional low-band blend."""
    from matchering.dsp import ms_to_lr
    from matchering.stage_helpers.match_frequencies import convolve as mg_convolve

    use_low = lb is not None and lb.enabled

    if not use_low:
        if treble_plan is not None:
            from remastered.treble_cutoff import match_frequencies_with_treble_hold

            return match_frequencies_with_treble_hold(
                target_mid,
                target_side,
                target_mid_loudest,
                reference_mid_loudest,
                target_side_loudest,
                reference_side_loudest,
                config,
                treble_plan,
            )
        from matchering.stages import __match_frequencies

        return __match_frequencies(
            target_mid,
            target_side,
            target_mid_loudest,
            reference_mid_loudest,
            target_side_loudest,
            reference_side_loudest,
            config,
        )

    mid_stock = _stock_matching_linear(
        target_mid_loudest, reference_mid_loudest, config, treble_plan
    )
    side_stock = _stock_matching_linear(
        target_side_loudest, reference_side_loudest, config, treble_plan
    )

    freqs, low_db = _low_band_gain_db(
        target_mid_level_matched.copy(),
        reference_mid.copy(),
        config.internal_sample_rate,
        lb,
    )
    mid_combined = _combined_matching_linear(
        freqs, low_db, mid_stock, config.internal_sample_rate, lb
    )
    side_combined = _combined_matching_linear(
        freqs, low_db, side_stock, config.internal_sample_rate, lb
    )
    del freqs, low_db, mid_stock, side_stock, target_mid_level_matched, reference_mid
    gc.collect()

    mid_fir = _fir_from_matching_linear(mid_combined)
    side_fir = _fir_from_matching_linear(side_combined)
    del mid_combined, side_combined
    gc.collect()

    result_mid = chunked_fft_convolve_mono(target_mid, mid_fir)
    result_side = chunked_fft_convolve_mono(target_side, side_fir)
    del mid_fir, side_fir
    result = ms_to_lr(result_mid, result_side)
    return result, result_mid