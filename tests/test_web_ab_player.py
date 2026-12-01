from __future__ import annotations

from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

from remastered.web.app import PACKAGE_DIR

AB_PLAYER_JS = Path(PACKAGE_DIR) / "static" / "ab-player.js"


@pytest.fixture
def jinja_env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(PACKAGE_DIR / "templates")),
        autoescape=select_autoescape(["html", "xml"]),
    )


def test_job_players_ab_compare_template(jinja_env: Environment) -> None:
    html = jinja_env.get_template("partials/job_players.html").render(
        job={"id": "job-abc"},
        audio_ok=True,
        mastered_ok=True,
        ab_compare_ok=True,
        mastered_download_filename="t (Remastered).wav",
        rights_notice_short="Rights notice",
    )
    assert 'data-ab-compare' in html
    assert "Original" in html
    assert "Remastered" in html
    assert 'data-audio="original"' in html
    assert 'data-audio="remastered"' in html
    assert 'preload="auto"' in html
    assert "controls" not in html.split("data-ab-compare")[1].split("ab-downloads")[0]
    assert "Download original" not in html
    assert "Download remastered" in html
    assert "/signup?next=" in html
    assert "Sign up free to download" in html
    assert "/audio?download" not in html
    assert "Rights notice" in html
    assert 'data-ab-repeat' in html
    assert "Repeat (R)" in html
    assert 'data-ab-loudness-match' in html
    assert "Match loudness (playback only)" in html
    loudness_btn = html.split("data-ab-loudness-match")[1].split("</button>")[0]
    assert 'aria-pressed="false"' in loudness_btn
    assert "ab-loudness-match-on" not in loudness_btn
    assert "data-ab-loudness-attenuation" not in html
    assert "downloads are unchanged" in html
    listen = html.index("data-ab-listen-toggle")
    transport = html.index('class="ab-transport"')
    loudness = html.index("data-ab-loudness-match")
    keys = html.index("ab-keys-hint")
    downloads = html.index("ab-downloads")
    assert listen < transport < loudness < keys < downloads


def test_ab_player_js_does_not_cancel_play_on_waiting_or_stalled() -> None:
    source = AB_PLAYER_JS.read_text(encoding="utf-8")
    assert 'addEventListener("stalled"' not in source
    assert "waiting" in source
    assert "onAudioWaiting" in source
    assert "userPauseBoth" in source
    waiting_idx = source.index('addEventListener("waiting"')
    waiting_block = source[waiting_idx : waiting_idx + 200]
    assert "userPauseBoth" not in waiting_block
    assert "pauseBoth" not in source


def test_ab_player_js_plays_synchronously_in_gesture_handler() -> None:
    source = AB_PLAYER_JS.read_text(encoding="utf-8")
    assert "startPlaybackFromGesture" in source
    assert "waitCanPlay" not in source
    click_idx = source.index('playBtn.addEventListener("click"')
    click_block = source[click_idx : click_idx + 280]
    assert "startPlaybackFromGesture()" in click_block


def test_ab_player_js_hybrid_repeat_engine() -> None:
    source = AB_PLAYER_JS.read_text(encoding="utf-8")
    assert "restartBothFromStart" in source
    assert "checkLoopRestart" in source
    assert "applyRepeatEngine" in source
    assert "DURATION_MATCH_EPSILON" in source
    assert "useNativeLoop" in source
    assert "original.loop = useNativeLoop" in source
    assert "pendingResumeOnVisible" in source
    assert "visibilitychange" in source
    assert "REPEAT_STORAGE_KEY" in source
    assert "localStorage" in source
    ended_idx = source.index("addEventListener(\"ended\"")
    ended_block = source[ended_idx : ended_idx + 120]
    assert "handleTrackEnded" in ended_block


def test_job_players_download_when_logged_in(jinja_env: Environment) -> None:
    html = jinja_env.get_template("partials/job_players.html").render(
        job={"id": "job-abc"},
        audio_ok=True,
        mastered_ok=True,
        ab_compare_ok=True,
        mastered_download_filename="t (Remastered).wav",
        rights_notice_short="Rights notice",
        auth_user={"id": "uid", "email_display": "u@x.com", "email_full": "u@x.com"},
    )
    assert "/media/job-abc/mastered?download=1" in html
    assert "/signup?next=" not in html


def test_job_players_single_when_only_mastered(jinja_env: Environment) -> None:
    html = jinja_env.get_template("partials/job_players.html").render(
        job={"id": "job-abc"},
        audio_ok=False,
        mastered_ok=True,
        ab_compare_ok=False,
        mastered_download_filename="t (Remastered).wav",
        rights_notice_short="Rights",
    )
    assert "data-ab-compare" not in html
    assert "<audio controls" in html
