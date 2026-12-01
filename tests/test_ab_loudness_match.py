from __future__ import annotations

from pathlib import Path

import pytest

from remastered.web.ab_loudness_match import (
    attenuation_db_to_linear,
    attenuation_db_to_volume_percent,
    format_playback_attenuation_indicator,
    format_remaster_volume_of_original_line,
    playback_attenuation_gains_db,
    playback_attenuation_gains_linear,
    remaster_volume_percent_of_original,
)
from remastered.web.app import PACKAGE_DIR

AB_LOUDNESS_JS = Path(PACKAGE_DIR) / "static" / "ab-loudness-match.js"
AB_PLAYER_JS = Path(PACKAGE_DIR) / "static" / "ab-player.js"


@pytest.mark.parametrize(
    ("lufs_original", "lufs_remastered", "expected"),
    [
        (-23.0, -17.0, (0.0, -6.0)),
        (-17.0, -23.0, (-6.0, 0.0)),
        (-18.5, -18.5, (0.0, 0.0)),
        (-30.0, -12.0, (0.0, -18.0)),
    ],
)
def test_playback_attenuation_only_lowers_louder_side(
    lufs_original: float,
    lufs_remastered: float,
    expected: tuple[float, float],
) -> None:
    assert playback_attenuation_gains_db(lufs_original, lufs_remastered) == expected


def test_playback_attenuation_never_boosts() -> None:
    orig_db, rem_db = playback_attenuation_gains_db(-20.0, -14.0)
    assert orig_db <= 0.0
    assert rem_db <= 0.0
    assert rem_db == pytest.approx(-6.0)
    lin_orig, lin_rem = playback_attenuation_gains_linear(-20.0, -14.0)
    assert lin_orig == pytest.approx(1.0)
    assert lin_rem == pytest.approx(10 ** (-6.0 / 20.0))


def test_playback_attenuation_non_finite_is_safe() -> None:
    assert playback_attenuation_gains_db(float("nan"), -14.0) == (0.0, 0.0)
    assert attenuation_db_to_linear(float("nan")) == 1.0
    assert attenuation_db_to_linear(3.0) == 1.0


def test_ab_loudness_match_js_exports_api() -> None:
    source = AB_LOUDNESS_JS.read_text(encoding="utf-8")
    assert "attenuationGainsDb" in source
    assert "integratedLoudnessLufs" in source
    assert "measureIntegratedLufsFromUrl" in source
    assert "RemasteredAbLoudnessMatch" in source


def test_ab_player_wires_loudness_match_toggle() -> None:
    source = AB_PLAYER_JS.read_text(encoding="utf-8")
    assert "[data-ab-loudness-match]" in source
    assert "[data-ab-loudness-attenuation]" not in source
    assert "loudnessMatchEnabled" in source
    assert "loudnessMeasureReady" in source
    assert "updateLoudnessAttenuationIndicator" not in source
    assert "scheduleLoudnessMeasurement" in source
    assert "RemasteredAbLoudnessMatch" in source
    assert "LOUDNESS_MATCH_STORAGE_KEY" in source
    assert "vol.value =" not in source


def test_ab_player_loudness_match_defaults_off_persists_explicit_choice() -> None:
    source = AB_PLAYER_JS.read_text(encoding="utf-8")
    assert "var loudnessMatchEnabled = false;" in source
    load_fn = source.split("function loadLoudnessMatchPreference", 1)[1].split("function saveLoudnessMatchPreference", 1)[0]
    assert 'stored === "0"' in load_fn
    assert 'stored === "1"' in load_fn
    assert "loudnessMatchEnabled = false" in load_fn


def test_attenuation_db_to_linear() -> None:
    assert attenuation_db_to_linear(-6.0) == pytest.approx(10 ** (-6.0 / 20.0))
    assert attenuation_db_to_linear(0.0) == 1.0
    assert attenuation_db_to_linear(-80.0) == pytest.approx(10 ** (-80.0 / 20.0))


@pytest.mark.parametrize(
    ("db", "expected_percent"),
    [
        (-2.6, 74),
        (-3.2, 69),
        (-6.0, 50),
        (-0.2, 98),
        (0.0, None),
        (-0.02, None),
    ],
)
def test_attenuation_db_to_volume_percent(db: float, expected_percent: int | None) -> None:
    assert attenuation_db_to_volume_percent(db) == expected_percent


@pytest.mark.parametrize(
    ("side", "db", "expected"),
    [
        ("remastered", -3.2, "Remastered 69% volume"),
        ("original", -6.0, "Original 50% volume"),
        ("remastered", -2.6, "Remastered 74% volume"),
        ("remastered", 0.0, None),
        ("original", -0.02, None),
        ("original", -0.2, "Original 98% volume"),
    ],
)
def test_format_playback_attenuation_indicator(
    side: str, db: float, expected: str | None
) -> None:
    assert format_playback_attenuation_indicator(side, db) == expected


def test_format_playback_attenuation_indicator_invalid_side() -> None:
    assert format_playback_attenuation_indicator("before", -3.0) is None


def test_remaster_volume_line_helpers_match_formula() -> None:
    assert remaster_volume_percent_of_original(-20.0, -26.0) == 200
    assert (
        format_remaster_volume_of_original_line(115) == "Remastered is 115% of original volume"
    )
