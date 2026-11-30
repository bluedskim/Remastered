from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from starlette.requests import Request

LOCALE_COOKIE = "remastered_locale"
SUPPORTED_LOCALES = frozenset({"en", "ko"})
DEFAULT_LOCALE = "en"

_LOCALES_DIR = Path(__file__).resolve().parent / "locales"

_ACCEPT_LANG_TOKEN = re.compile(
    r"^\s*(?P<tag>[a-zA-Z*][a-zA-Z0-9*_-]*)(?:\s*;\s*q\s*=\s*(?P<q>[01](?:\.\d{0,3})?))?\s*$"
)


def merge_vary(existing: str | None, *names: str) -> str:
    parts: list[str] = []
    if existing:
        for piece in existing.split(","):
            name = piece.strip()
            if name and name not in parts:
                parts.append(name)
    for name in names:
        if name not in parts:
            parts.append(name)
    return ", ".join(parts)


def _normalize_locale_tag(tag: str) -> str | None:
    primary = tag.lower().split("-", 1)[0]
    if primary == "ko":
        return "ko"
    if primary == "en":
        return "en"
    return None


def parse_accept_language(header: str | None) -> str:
    """Return ko only when a ko/ko-* range has the highest q-value; otherwise en."""
    if not header:
        return DEFAULT_LOCALE

    entries: list[tuple[float, int, str]] = []
    for index, raw in enumerate(header.split(",")):
        match = _ACCEPT_LANG_TOKEN.match(raw)
        if not match:
            continue
        tag = match.group("tag")
        if tag == "*":
            continue
        q_str = match.group("q")
        q = 1.0 if q_str is None else float(q_str)
        locale = _normalize_locale_tag(tag)
        if locale is None:
            continue
        entries.append((q, index, locale))

    if not entries:
        return DEFAULT_LOCALE

    entries.sort(key=lambda item: (-item[0], item[1]))
    winner = entries[0][2]
    return "ko" if winner == "ko" else DEFAULT_LOCALE


def _locale_from_cookie(request: Request) -> str | None:
    raw = request.cookies.get(LOCALE_COOKIE)
    if raw in SUPPORTED_LOCALES:
        return raw
    return None


def resolve_locale(request: Request) -> str:
    cookie = _locale_from_cookie(request)
    if cookie is not None:
        return cookie
    return parse_accept_language(request.headers.get("accept-language"))


@lru_cache
def _load_catalog(locale: str) -> dict[str, Any]:
    path = _LOCALES_DIR / f"{locale}.json"
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def catalog_flat_keys(catalog: dict[str, Any], prefix: str = "") -> set[str]:
    keys: set[str] = set()
    for key, value in catalog.items():
        full = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            keys |= catalog_flat_keys(value, full)
        else:
            keys.add(full)
    return keys


def _lookup_key(catalog: dict[str, Any], key: str) -> str | None:
    if key in catalog and isinstance(catalog[key], str):
        return catalog[key]
    node: Any = catalog
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, str) else None


def _format_message(message: str, params: dict[str, Any]) -> str:
    out = message
    for name, value in params.items():
        out = out.replace("{" + name + "}", str(value))
    return out


class Translator:
    def __init__(self, locale: str) -> None:
        self.locale = locale if locale in SUPPORTED_LOCALES else DEFAULT_LOCALE
        self._catalog = _load_catalog(self.locale)
        self._en_catalog = _load_catalog("en") if self.locale != "en" else self._catalog

    def t(self, key: str, **params: Any) -> str:
        message = _lookup_key(self._catalog, key)
        if message is None and self.locale != "en":
            message = _lookup_key(self._en_catalog, key)
        if message is None:
            message = key
        if params:
            return _format_message(message, params)
        return message

    def messages_for_client(self) -> dict[str, str]:
        """Flat string map for inline JSON on the page."""

        def flatten(node: dict[str, Any], prefix: str = "") -> dict[str, str]:
            out: dict[str, str] = {}
            for key, value in node.items():
                full = f"{prefix}.{key}" if prefix else key
                if isinstance(value, dict):
                    out.update(flatten(value, full))
                elif isinstance(value, str):
                    out[full] = value
            return out

        return flatten(self._catalog)


def locale_template_context(request: Request) -> dict[str, Any]:
    locale = getattr(request.state, "locale", DEFAULT_LOCALE)
    translator: Translator = getattr(
        request.state, "translator", Translator(DEFAULT_LOCALE)
    )
    return {
        "locale": locale,
        "t": translator.t,
        "locale_messages_json": json.dumps(
            translator.messages_for_client(), ensure_ascii=False
        ),
    }


def response_varies_by_locale(path: str) -> bool:
    if path.startswith("/static/") or path.startswith("/media/"):
        return False
    if path in ("/health", "/favicon.ico", "/robots.txt", "/sitemap.xml"):
        return False
    if path.startswith("/api/") or not path.startswith("/"):
        return path.startswith("/api/")
    return True