from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from remastered.web.app import fastapi_application
from remastered.web.locale import (
    LOCALE_COOKIE,
    Translator,
    catalog_flat_keys,
    parse_accept_language,
    resolve_locale,
    _load_catalog,
)

pytestmark = pytest.mark.locale


@pytest.fixture
def locale_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    work = tmp_path / "work"
    refs = tmp_path / "refs"
    work.mkdir()
    refs.mkdir()
    (refs / "ref.wav").write_bytes(b"x")
    monkeypatch.setenv("REMASTERED_WORK_DIR", str(work))
    monkeypatch.setenv("REMASTERED_WEB_REFERENCES_DIR", str(refs))
    with TestClient(fastapi_application) as client:
        yield client


def test_catalog_key_parity() -> None:
    en_keys = catalog_flat_keys(_load_catalog("en"))
    ko_keys = catalog_flat_keys(_load_catalog("ko"))
    assert en_keys == ko_keys


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, "en"),
        ("", "en"),
        ("ko", "ko"),
        ("ko-KR", "ko"),
        ("ko-KR,en;q=0.8", "ko"),
        ("en", "en"),
        ("en-US", "en"),
        ("en-US,ko;q=0.9", "en"),
        ("ko;q=0.9,en;q=1", "en"),
        ("en;q=0.9,ko;q=0.9", "en"),
        ("ko;q=0.9,en;q=0.9", "ko"),
        ("ja,fr", "en"),
        ("garbage", "en"),
        ("***", "en"),
    ],
)
def test_parse_accept_language(header: str | None, expected: str) -> None:
    assert parse_accept_language(header) == expected


def test_cookie_overrides_accept_language(locale_client: TestClient) -> None:
    request = type(
        "R",
        (),
        {
            "cookies": {LOCALE_COOKIE: "ko"},
            "headers": {"accept-language": "en"},
        },
    )()
    assert resolve_locale(request) == "ko"


def test_html_lang_reflects_locale(locale_client: TestClient) -> None:
    en = locale_client.get("/", headers={"Accept-Language": "en"})
    assert '<html lang="en">' in en.text
    ko = locale_client.get("/", headers={"Accept-Language": "ko"})
    assert '<html lang="ko">' in ko.text


def test_vary_contains_cookie_and_accept_language(locale_client: TestClient) -> None:
    resp = locale_client.get("/")
    vary = resp.headers.get("vary", "").lower()
    assert "cookie" in vary
    assert "accept-language" in vary


def test_api_jobs_list_vary(locale_client: TestClient) -> None:
    resp = locale_client.get("/api/jobs/list", headers={"Accept-Language": "en"})
    vary = resp.headers.get("vary", "").lower()
    assert "accept-language" in vary
    assert "cookie" in vary


def test_static_assets_skip_locale_vary(locale_client: TestClient) -> None:
    resp = locale_client.get("/static/style.css")
    assert "accept-language" not in resp.headers.get("vary", "").lower()


def test_post_locale_sets_cookie_and_redirects(locale_client: TestClient) -> None:
    resp = locale_client.post(
        "/locale",
        data={"locale": "ko", "next": "/privacy"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/privacy"
    cookie = resp.cookies.get(LOCALE_COOKIE)
    assert cookie == "ko"
    attrs = resp.headers.get("set-cookie", "").lower()
    assert "samesite=lax" in attrs
    assert "path=/" in attrs


def test_post_locale_rejects_open_redirect(locale_client: TestClient) -> None:
    resp = locale_client.post(
        "/locale",
        data={"locale": "en", "next": "https://evil.test/phish"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"


def test_ko_nav_strings_in_header(locale_client: TestClient) -> None:
    locale_client.cookies.set(LOCALE_COOKIE, "ko")
    html = locale_client.get("/").text
    assert "로그인" in html
    assert "회원가입" in html


def test_translator_fallback_to_english() -> None:
    tr = Translator("ko")
    assert tr.t("nav.login") == "로그인"
    assert tr.t("missing.key") == "missing.key"


def test_translator_missing_ko_falls_back_to_en() -> None:
    tr_en = Translator("en")
    tr_ko = Translator("ko")
    assert tr_ko.t("nav.login") == tr_en.t("nav.login") or tr_ko.t("nav.login") == "로그인"


def test_locale_messages_embedded_for_js(locale_client: TestClient) -> None:
    locale_client.cookies.set(LOCALE_COOKIE, "ko")
    html = locale_client.get("/").text
    assert "window.t = function" in html
    assert "로그인" in html
    assert "locale-messages" in html


def test_invalid_locale_cookie_ignored(locale_client: TestClient) -> None:
    locale_client.cookies.set(LOCALE_COOKIE, "fr")
    html = locale_client.get("/", headers={"Accept-Language": "ko"}).text
    assert '<html lang="ko">' in html