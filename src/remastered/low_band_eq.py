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


def _welch_psd_db_chunked(mono: np.ndarray, sample_rate: int) -> tuple[np.ndarray, np.ndarray]:
    """Average Welch PSD (dB magnitude) over the full file with bounded memory."""
    mono = np.asarray(mono, dtype=np.float64, order="C")
    n = len(mono)
    nperseg = WELCH_NPERSEG
    if n < nperseg:
        nperseg = max(256, n // 2) | 1
    step = nperseg
    accum: np.ndarray | None = None
    count = 0
    freqs_out: np.ndarray | None = None
    for start in range(0, n, step):
        seg = mono[start : start + nperseg]
        if len(seg) < nperseg // 4:
            continue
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
        mag = np.sqrt(np.maximum(psd, 0.0, dtype=np.float64))
        if accum is None:
            accum = mag.astype(np.float64, copy=False)
            freqs_out = freqs
        else:
            accum += mag
        count += 1
        del seg, psd, mag
    if accum is None or freqs_out is None or count == 0:
        freqs_out = np.fft.rfftfreq(nperseg, 1.0 / sample_rate)
        return freqs_out, np.zeros_like(freqs_out)
    accum /= count
    mag_db = 20.0 * np.log10(np.maximum(accum, 1e-20))
    del accum
    return freqs_out, mag_db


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
    freqs_t, db_t = _welch_psd_db_chunked(target_mid, sample_rate)
    freqs_r, db_r = _welch_psd_db_chunked(reference_mid, sample_rate)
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


def _cap_low_vs_stock(
    freqs_hz: np.ndarray,
    low_db: np.ndarray,
    stock_linear: np.ndarray,
    sample_rate: int,
    lb: LowBandEqConfig,
) -> np.ndarray:
    grid = sample_rate * 0.5 * np.linspace(0, 1, len(stock_linear))
    stock_db = 20.0 * np.log10(np.maximum(stock_linear, 1e-12))
    out_db = np.zeros_like(low_db)
    extra = lb.extra_db_vs_stock
    boost_cap = lb.absolute_boost_ceiling_db
    for i, f in enumerate(freqs_hz):
        if f <= 0:
            out_db[i] = 0.0
            continue
        s_db = float(np.interp(f, grid, stock_db, left=stock_db[1], right=stock_db[-1]))
        want = float(low_db[i])
        clamped = float(np.clip(want, s_db - extra, s_db + extra))
        max_boost = boost_cap  # vs 0 dB correction (unity)
        clamped = min(clamped, max_boost)
        out_db[i] = clamped
    return out_db


def _combined_matching_linear(
    freqs_hz: np.ndarray,
    low_gain_db: np.ndarray,
    stock_linear: np.ndarray,
    sample_rate: int,
    lb: LowBandEqConfig,
) -> np.ndarray:
    capped_low_db = _cap_low_vs_stock(freqs_hz, low_gain_db, stock_linear, sample_rate, lb)
    n_bins = FIR_TAPS // 2 + 1
    grid = sample_rate * 0.5 * np.linspace(0, 1, n_bins)
    grid_stock = sample_rate * 0.5 * np.linspace(0, 1, len(stock_linear))
    stock_db = 20.0 * np.log10(np.maximum(stock_linear, 1e-12))
    stock_full = np.interp(grid, grid_stock, stock_db, left=stock_db[1], right=stock_db[-1])
    low_on_grid = np.interp(
        grid,
        freqs_hz,
        capped_low_db,
        left=0.0,
        right=0.0,
    )
    combined_db = np.empty_like(grid)
    for i, f in enumerate(grid):
        w = _blend_weight(float(f))
        low_lin = 10.0 ** (low_on_grid[i] / 20.0)
        stock_lin = 10.0 ** (stock_full[i] / 20.0)
        blend_lin = w * low_lin + (1.0 - w) * stock_lin
        combined_db[i] = 20.0 * np.log10(max(blend_lin, 1e-12))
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