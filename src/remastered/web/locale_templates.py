from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from starlette.requests import Request
from starlette.templating import Jinja2Templates

from remastered.web.locale import locale_template_context


class LocalizedJinja2Templates(Jinja2Templates):
    def TemplateResponse(  # type: ignore[override]
        self,
        request: Request,
        name: str,
        context: dict[str, Any] | None = None,
        status_code: int = 200,
        headers: Mapping[str, str] | None = None,
        media_type: str | None = None,
        background: Any | None = None,
    ) -> Any:
        merged = {**locale_template_context(request), **(context or {})}
        return super().TemplateResponse(
            request,
            name,
            merged,
            status_code=status_code,
            headers=headers,
            media_type=media_type,
            background=background,
        )