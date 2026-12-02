from __future__ import annotations

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Message

from remastered.web.locale import (
    Translator,
    merge_vary,
    resolve_locale,
    response_varies_by_locale,
)


class LocaleMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        locale = resolve_locale(request)
        request.state.locale = locale
        request.state.translator = Translator(locale)
        vary_path = response_varies_by_locale(request.url.path)

        if not vary_path:
            return await call_next(request)

        async def call_next_send(request: Request) -> Response:
            response = await call_next(request)
            existing = response.headers.get("vary")
            merged = merge_vary(existing, "Cookie", "Accept-Language")
            response.headers["vary"] = merged
            return response

        return await call_next_send(request)