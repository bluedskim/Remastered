from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from remastered.web.auth_redirect import post_auth_redirect_target, safe_next_path
from remastered.web.auth_settings import auth_cookie_secure
from remastered.web.locale import LOCALE_COOKIE, SUPPORTED_LOCALES
from remastered.web.settings import WebSettings

router = APIRouter()


def register_locale_routes(app) -> None:
    @router.post("/locale")
    def set_locale(
        request: Request,
        locale: str = Form(...),
        next: str = Form("/"),
    ) -> RedirectResponse:
        chosen = locale.strip().lower()
        if chosen not in SUPPORTED_LOCALES:
            chosen = "en"
        safe = safe_next_path(next) or "/"
        target = post_auth_redirect_target(safe)
        response = RedirectResponse(target, status_code=303)
        ws = WebSettings()
        response.set_cookie(
            key=LOCALE_COOKIE,
            value=chosen,
            max_age=365 * 24 * 60 * 60,
            samesite="lax",
            secure=auth_cookie_secure(ws.public_base_url),
            path="/",
        )
        return response

    app.include_router(router)