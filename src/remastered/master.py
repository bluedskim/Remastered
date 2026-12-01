from __future__ import annotations

import gc
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import matchering as mg
import numpy as np
from matchering.dsp import amplify
from matchering.limiter import limit

from remastered.config import BitDepth
from remastered.paths import ensure_dir
from remastered.stereo_width import (
    DEFAULT_STEREO_WIDTH_MODE,
    StereoWidthMode,
    follow_reference_stereo_width,
    hold_stereo_width_target,
    preserve_stereo_width,
    stereo_side_mid_ratio_db,
)
from remastered.config import resolve_settings
from remastered.low_band_eq import LowBandEqConfig, match_frequencies_with_low_band
from remastered.treble_cutoff import (
    TrebleHoldPlan,
    treble_hold_log_message,
)

logger = logging.getLogger(__name__)


@dataclass
class MasterResult:
    output_path: Path
    preview_path: Path | None


def _matchering_no_limiter(
    target: np.ndarray,
    reference: np.ndarray,
    config: mg.Config,
    *,
    treble_hold_plan: TrebleHoldPlan | None = None,
    use_stock_frequency_match: bool = True,
    low_band: LowBandEqConfig | None = None,
) -> tuple[np.ndarray, float]:
    from matchering.stages import __correct_levels, __match_levels

    (
        target_mid,
        target_side,
        final_amplitude_coefficient,
        target_mid_loudest_pieces,
        target_side_loudest_pieces,
        reference_mid_loudest_pieces,
        reference_side_loudest_pieces,
        target_divisions,
        target_piece_size,
        reference_match_rms,
    ) = __match_levels(target, reference, config)

    plan = None if use_stock_frequency_match else treble_hold_plan

    result_no_limiter, result_no_limiter_mid = match_frequencies_with_low_band(
        target_mid,
        target_side,
        target_mid_loudest_pieces,
        reference_mid_loudest_pieces,
        target_side_loudest_pieces,
        reference_side_loudest_pieces,
        target_mid,
        0.5 * (reference[:, 0] + reference[:, 1]),
        config,
        treble_plan=plan,
        lb=low_band,
    )
    del (
        target_mid_loudest_pieces,
        target_side_loudest_pieces,
        reference_mid_loudest_pieces,
        reference_side_loudest_pieces,
    )
    gc.collect()

    result_no_limiter = __correct_levels(
        result_no_limiter,
        result_no_limiter_mid,
        target_divisions,
        target_piece_size,
        reference_match_rms,
        config,
    )
    return result_no_limiter, final_amplitude_coefficient


def _load_and_check_pair(
    target_wav: Path,
    reference_wav: Path,
    config: mg.Config,
) -> tuple[np.ndarray, np.ndarray, int]:
    from matchering.checker import check, check_equality
    from matchering.loader import load

    temp_folder = config.temp_folder or str(Path(target_wav).parent)
    target, target_sr = load(str(target_wav), "target", temp_folder)
    target, target_sr = check(target, target_sr, config, "target")
    reference, reference_sr = load(str(reference_wav), "reference", temp_folder)
    reference, reference_sr = check(reference, reference_sr, config, "reference")
    if not config.allow_equality:
        check_equality(target, reference)
    if (
        not (target_sr == reference_sr == config.internal_sample_rate)
        or target.shape[1] != 2
        or reference.shape[1] != 2
    ):
        from matchering.log import Code, ModuleError

        raise ModuleError(Code.ERROR_VALIDATION)
    return target, reference, int(config.internal_sample_rate)


def _finalize_limited(
    audio: np.ndarray,
    final_amplitude_coefficient: float,
    config: mg.Config,
) -> np.ndarray:
    limited = limit(audio, config)
    return amplify(limited, final_amplitude_coefficient)


def run_matchering(
    target_wav: Path,
    reference_wav: Path,
    out_dir: Path,
    *,
    bit_depth: BitDepth = 16,
    preview: bool = False,
    stem: str = "mastered",
    stereo_width: StereoWidthMode = DEFAULT_STEREO_WIDTH_MODE,
    keep_source_treble_above_reference_cutoff: bool = True,
    low_band_eq: bool | None = None,
    log_line: Callable[[str], None] | None = None,
) -> MasterResult:
    """matchering으로 target을 reference에 맞춰 마스터링합니다."""
    ensure_dir(out_dir)
    if not target_wav.is_file():
        raise FileNotFoundError(f"Target file not found: {target_wav}")
    if not reference_wav.is_file():
        raise FileNotFoundError(f"Reference file not found: {reference_wav}")

    def _log(msg: str) -> None:
        if log_line:
            log_line(msg)
        logger.info(msg)

    suffix = "16" if bit_depth == 16 else "24"
    output_path = out_dir / f"{stem}_{suffix}bit.wav"
    subtype = "PCM_16" if bit_depth == 16 else "PCM_24"
    preview_path: Path | None = None
    preview_result: mg.Result | None = None
    if preview:
        preview_path = out_dir / f"{stem}_preview.wav"
        preview_result = mg.pcm16(str(preview_path))

    config = mg.Config()
    config.temp_folder = str(out_dir / ".matchering_tmp")
    ensure_dir(Path(config.temp_folder))

    logger.info(
        "matchering 시작: target=%s reference=%s bit=%s stereo_width=%s",
        target_wav,
        reference_wav,
        bit_depth,
        stereo_width,
    )

    target, reference, sample_rate = _load_and_check_pair(target_wav, reference_wav, config)
    target_snapshot = np.copy(target)

    settings = resolve_settings()
    lb_enabled = settings.low_band_eq if low_band_eq is None else low_band_eq
    low_band = LowBandEqConfig(
        enabled=lb_enabled,
        extra_db_vs_stock=settings.low_band_eq_extra_db_vs_stock,
        absolute_boost_ceiling_db=settings.low_band_eq_absolute_boost_ceiling_db,
    )
    sm_orig = stereo_side_mid_ratio_db(target_snapshot)
    _log(f"Stereo width (original Side/Mid): {sm_orig:.2f} dB")

    treble_hold_plan: TrebleHoldPlan | None = None
    detected_fc: float | None = None
    use_stock_frequency_match = not keep_source_treble_above_reference_cutoff
    if keep_source_treble_above_reference_cutoff:
        from remastered.treble_cutoff import detect_hard_reference_cutoff

        detected_fc = detect_hard_reference_cutoff(reference, sample_rate)
        treble_hold_plan = TrebleHoldPlan.resolve(reference, target, sample_rate)
        use_stock_frequency_match = treble_hold_plan is None

    pre_limiter, final_amp = _matchering_no_limiter(
        target,
        reference,
        config,
        treble_hold_plan=treble_hold_plan,
        use_stock_frequency_match=use_stock_frequency_match,
        low_band=low_band,
    )
    if low_band.enabled:
        _log("Low-band EQ: on (whole-file Welch, blended with stock matchering below ~125 Hz)")
    else:
        _log("Low-band EQ: off")
    if keep_source_treble_above_reference_cutoff:
        _log(treble_hold_log_message(treble_hold_plan, detected_fc))
    sm_pre = stereo_side_mid_ratio_db(pre_limiter)
    _log(f"Stereo width (after mastering, before correction): {sm_pre:.2f} dB")

    if stereo_width == "preserve":
        corrected = preserve_stereo_width(target_snapshot, pre_limiter, sample_rate)
        sm_corr = stereo_side_mid_ratio_db(corrected)
        _log(f"Stereo width (after width correction): {sm_corr:.2f} dB")
    else:
        corrected, decision = follow_reference_stereo_width(
            target_snapshot, reference, pre_limiter, sample_rate
        )
        ref_sm = stereo_side_mid_ratio_db(reference)
        _log(f"Stereo width (reference Side/Mid): {ref_sm:.2f} dB")
        if decision.source_sm_db >= decision.reference_sm_db:
            _log(
                "Stereo width: source already wider than reference; "
                f"kept source width ({decision.mastered_sm_db:.2f} → "
                f"{decision.result_sm_db:.2f} dB S/M, reference "
                f"{decision.reference_sm_db:.2f} dB)"
            )
        else:
            _log(
                "Stereo width: source narrower than reference; "
                f"opened toward reference ({decision.mastered_sm_db:.2f} → "
                f"{decision.result_sm_db:.2f} dB S/M, target {decision.reference_sm_db:.2f} dB)"
            )

    del pre_limiter, target, reference
    gc.collect()

    limited = _finalize_limited(corrected, final_amp, config)
    sm_limited = stereo_side_mid_ratio_db(limited)
    _log(f"Stereo width (after limiter): {sm_limited:.2f} dB")

    final = hold_stereo_width_target(corrected, limited, sample_rate)
    del corrected
    gc.collect()
    sm_final = stereo_side_mid_ratio_db(final)
    if abs(sm_final - sm_limited) >= 0.05:
        _log(
            "Stereo width: restored target after limiter "
            f"({sm_limited:.2f} → {sm_final:.2f} dB S/M)"
        )

    from matchering.saver import save

    save(str(output_path), final, sample_rate, subtype)
    if preview_result is not None:
        from matchering.preview_creator import create_preview

        create_preview(target_snapshot, final, config, None, preview_result)

    if not output_path.is_file():
        raise RuntimeError("matchering did not produce an output file")

    logger.info("마스터링 완료: %s", output_path)
    return MasterResult(output_path=output_path, preview_path=preview_path if preview else None)
