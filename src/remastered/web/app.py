from __future__ import annotations

from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from remastered.config import resolve_settings
from remastered.web.db import WEB_STAGES, JobStore
from remastered.web.auth_display import format_account_email_display
from remastered.web.auth_redirect import request_prefers_auth_redirect, signup_url
from remastered.web.auth_routes import register_auth_routes
from remastered.web.anon_visit import ensure_identity_with_anon_visit
from remastered.web.identity import (
    RequestIdentity,
    client_ip,
    session_middleware_kwargs,
)
from remastered.web.home_demo_samples import resolve_home_demo_samples
from remastered.web.download_filenames import (
    media_download_filename,
    video_remastered_download_filename,
)
from remastered.web.job_video_download import (
    built_video_path,
    get_video_build_manager,
    init_video_build_manager,
    job_video_download_eligible,
    mp4_top_level_has_moov,
)
from remastered.web.retention_exempt import retention_exempt_for_identity
from remastered.web.video_download_access import video_download_allowed_for_identity
from remastered.web.job_feedback_ui import (
    enrich_feedback_rows_for_admin,
    enrich_jobs_list_feedback,
    job_feedback_template_context,
)
from remastered.web.job_memo import (
    MEMO_INVALID_BODY_MESSAGE,
    MEMO_SAVE_FAILED_MESSAGE,
    normalize_job_memo,
)
from remastered.web.media import (
    RETENTION_MESSAGE,
    media_exists,
    media_file_response,
    media_unavailable_message,
    resolve_job_media_path,
)
from remastered.web.job_queue import job_status_display
from remastered.web.notices import rights_notice_lines, rights_notice_short
from remastered.web.locale_ui import (
    localized_remaster_volume_line,
    localized_retention_message,
    localized_rights_notice_lines,
    localized_rights_notice_short,
    localize_enriched_job,
    prepare_localized_job_logs,
    t_from_request,
    translator_from_request,
)
from remastered.web.job_reference_snapshot import (
    is_job_upload_reference_snapshot,
    snapshot_upload_reference_for_job,
)
from remastered.web.job_retry import build_job_retry_form_payload
from remastered.web.job_user_messages import prepare_job_logs
from remastered.web.job_titles import job_display_title
from remastered.web.job_storage import job_media_storage_owner_id
from remastered.web.job_ui import enrich_job_ui
from remastered.web.reference_display import build_reference_options
from remastered.web.reference_prefs import (
    ReferencePrefs,
    merge_client_prefs,
    prefs_from_store_row,
    sanitize_prefs_for_owner,
    with_active_tab,
)
from remastered.web.reference_youtube import (
    CHOOSE_REFERENCE_FILE,
    ENTER_REFERENCE_YOUTUBE_URL,
    REFERENCE_SOURCE_MODES,
    SELECT_PRESET_REFERENCE,
    ensure_reference_differs_from_source,
    parse_reference_youtube_url,
    youtube_reference_path_key,
)
from remastered.web.cleanup import remove_job_record_and_media
from remastered.web.resilience import MediaStreamLimitMiddleware, mount_health_router
from remastered.web.static_assets import init_static_hashes, static_path_url, static_url
from remastered.web.locale import DEFAULT_LOCALE, Translator
from remastered.web.locale_middleware import LocaleMiddleware
from remastered.web.locale_routes import register_locale_routes
from remastered.web.locale_templates import LocalizedJinja2Templates
from remastered.web.static_cache import StaticAndHtmlCacheMiddleware
from remastered.web.settings import WebSettings
from remastered.web.worker import JobWorker, build_worker
from remastered.stereo_width import DEFAULT_STEREO_WIDTH_MODE, VALID_STEREO_WIDTH_MODES
from remastered.web.youtube_meta import fetch_youtube_video_meta, try_fetch_youtube_video_meta
from remastered.web.youtube_thumb_cache import (
    THUMB_CACHE_CONTROL,
    THUMB_PLACEHOLDER_SVG,
    PLACEHOLDER_CACHE_CONTROL,
    ensure_thumb_cached,
    is_valid_youtube_video_id,
    thumb_cache_path,
)
from remastered.web.seo import (
    SITE_DESCRIPTION,
    absolute_url,
    build_robots_txt,
    build_sitemap_xml,
    home_json_ld,
    web_page_json_ld,
)
from remastered.youtube_url import normalize_youtube_url

PACKAGE_DIR = Path(__file__).resolve().parent
STATIC_DIR = PACKAGE_DIR / "static"
init_static_hashes(STATIC_DIR)
templates = LocalizedJinja2Templates(directory=str(PACKAGE_DIR / "templates"))
_default_translator = Translator(DEFAULT_LOCALE)
templates.env.globals["t"] = _default_translator.t
templates.env.globals["locale"] = DEFAULT_LOCALE
templates.env.globals["locale_messages"] = _default_translator.messages_for_client()
templates.env.globals["job_display_title"] = job_display_title
templates.env.globals["static_url"] = static_url
templates.env.globals["site_description"] = SITE_DESCRIPTION


def _merge_seo_context(
    request: Request,
    ctx: dict[str, object],
    *,
    path: str | None = None,
    title: str = "Remastered",
    description: str | None = None,
    json_ld: dict | list | None = None,
    og_type: str = "website",
) -> dict[str, object]:
    ws = _web_settings()
    page_path = path if path is not None else request.url.path
    desc = description or SITE_DESCRIPTION
    ctx["site_description"] = SITE_DESCRIPTION
    ctx["seo_page_title"] = title
    ctx["seo_meta_description"] = desc
    ctx["seo_canonical_url"] = absolute_url(page_path, ws)
    ctx["seo_og_image_url"] = absolute_url(static_url("icon-512.png"), ws)
    ctx["seo_og_type"] = og_type
    if json_ld is not None:
        ctx["seo_json_ld"] = json_ld
    return ctx
templates.env.globals["static_path_url"] = static_path_url

STAGE_LABELS = {
    "download": "Download",
    "master": "Mastering",
}

TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "cancelled"})

JOBS_LIST_PAGE_SIZE = 20

DOWNLOAD_REQUIRES_SIGN_IN = "Sign in required to download the remastered file."

PRIVACY_NOTICE = (
    "Without signing in, remaster results last only for your current browser visit; "
    "reference tab, preset, and YouTube URL choices are remembered in your browser "
    "(uploaded reference files are not). "
    "Signed-in accounts keep jobs for the retention period and remember your last "
    "source and reference choices, including uploaded reference files stored with "
    "your account. "
    "If you sign up, we also store email and a password hash."
)


def _web_settings() -> WebSettings:
    return WebSettings()


def _job_db_path() -> Path:
    settings = resolve_settings()
    return settings.work_dir / "remastered_jobs.db"


@asynccontextmanager
async def _lifespan(app: FastAPI):
    app.state.static_hashes = init_static_hashes(STATIC_DIR)
    store = JobStore(_job_db_path())
    settings = resolve_settings()
    worker = build_worker(store)
    worker.start()
    app.state.store = store
    app.state.worker = worker
    app.state.video_build_manager = init_video_build_manager(settings.work_dir)
    yield
    worker.stop()


fastapi_application = FastAPI(title="Remastered", lifespan=_lifespan)
ws_init = _web_settings()
fastapi_application.add_middleware(
    ProxyHeadersMiddleware, trusted_hosts=ws_init.trusted_proxy_ips
)
fastapi_application.mount(
    "/static", StaticFiles(directory=str(PACKAGE_DIR / "static")), name="static"
)

from starlette.middleware.sessions import SessionMiddleware  # noqa: E402

from remastered.web.signup_source_middleware import SignupSourceCaptureMiddleware  # noqa: E402

fastapi_application.add_middleware(SignupSourceCaptureMiddleware)
fastapi_application.add_middleware(
    SessionMiddleware,
    **session_middleware_kwargs(ws_init.public_base_url, ws_init.session_secret),
)
fastapi_application.add_middleware(
    MediaStreamLimitMiddleware,
    max_streams=ws_init.max_concurrent_media_streams,
)
fastapi_application.add_middleware(StaticAndHtmlCacheMiddleware)
fastapi_application.add_middleware(LocaleMiddleware)


@fastapi_application.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@fastapi_application.get("/api/youtube/meta")
async def youtube_video_meta(url: str = "") -> JSONResponse:
    raw = (url or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="URL is required.")
    try:
        meta = await run_in_threadpool(fetch_youtube_video_meta, raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    payload = meta.as_dict()
    ws = _web_settings()
    payload["max_source_duration_seconds"] = ws.max_source_duration_seconds
    if meta.duration_seconds is not None:
        payload["exceeds_source_limit"] = (
            meta.duration_seconds > ws.max_source_duration_seconds
        )
    return JSONResponse(payload)


@fastapi_application.get("/robots.txt", response_class=PlainTextResponse)
def robots_txt() -> PlainTextResponse:
    return PlainTextResponse(
        build_robots_txt(_web_settings()),
        media_type="text/plain; charset=utf-8",
    )


@fastapi_application.get("/sitemap.xml")
def sitemap_xml() -> Response:
    return Response(
        content=build_sitemap_xml(_web_settings()),
        media_type="application/xml; charset=utf-8",
    )


@fastapi_application.get("/opensource", response_class=HTMLResponse)
def opensource_page(request: Request) -> HTMLResponse:
    ws = _web_settings()
    desc = "Open-source licenses and attribution for Remastered and its dependencies."
    ctx = {**_privacy_template_context(), **_opensource_template_context()}
    _merge_seo_context(
        request,
        ctx,
        path="/opensource",
        title="Open source — Remastered",
        description=desc,
        json_ld=web_page_json_ld(
            name="Open source",
            path="/opensource",
            description=desc,
            ws=ws,
        ),
    )
    return templates.TemplateResponse(request, "opensource.html", ctx)


@fastapi_application.get("/favicon.ico", include_in_schema=False)
def favicon_ico() -> FileResponse:
    path = STATIC_DIR / "favicon.ico"
    return FileResponse(
        path,
        media_type="image/vnd.microsoft.icon",
        headers={"Cache-Control": "public, max-age=86400"},
    )


def get_store(request: Request) -> JobStore:
    return request.app.state.store


def get_worker(request: Request) -> JobWorker:
    return request.app.state.worker


def require_identity(request: Request, store: JobStore = Depends(get_store)) -> RequestIdentity:
    return ensure_identity_with_anon_visit(request, store)


def require_account(identity: RequestIdentity = Depends(require_identity)) -> RequestIdentity:
    if not identity.account_id:
        raise HTTPException(status_code=401, detail="Sign in required.")
    return identity


@fastapi_application.get("/privacy", response_class=HTMLResponse)
def privacy_page(
    request: Request,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> HTMLResponse:
    ws = _web_settings()
    desc = (
        "Privacy policy for Remastered: how we handle YouTube sources, "
        "job audio, and automatic file retention."
    )
    ctx = _privacy_template_context(identity, store)
    _merge_seo_context(
        request,
        ctx,
        path="/privacy",
        title="Privacy — Remastered",
        description=desc,
        json_ld=web_page_json_ld(
            name="Privacy",
            path="/privacy",
            description=desc,
            ws=ws,
        ),
    )
    return templates.TemplateResponse(request, "privacy.html", ctx)


def _reference_prefs_for_identity(
    identity: RequestIdentity,
    store: JobStore,
    ws: WebSettings,
) -> dict[str, str] | None:
    if not identity.account_id:
        return None
    raw = store.get_reference_prefs(identity.account_id)
    if not raw:
        return None
    prefs = ReferencePrefs(
        tab=raw["tab"],
        preset_name=raw["preset_name"],
        preset_library=raw["preset_library"],
        youtube_url=raw["youtube_url"],
        upload_filename=raw["upload_filename"],
        source_youtube_url=raw.get("source_youtube_url", ""),
        final_tp_protection=bool(raw.get("final_tp_protection", True)),
    )
    owner_id = identity.account_id
    shared_refs = _list_reference_files(ws.references_path)
    user_refs = _list_reference_files(_owner_references_dir(owner_id))
    sanitized = sanitize_prefs_for_owner(
        prefs,
        shared_refs=shared_refs,
        user_refs=user_refs,
        user_refs_dir=_owner_references_dir(owner_id),
    )
    return sanitized.to_client_dict()


def _save_reference_prefs(
    store: JobStore,
    account_id: str,
    prefs: ReferencePrefs,
    ws: WebSettings,
) -> ReferencePrefs:
    shared_refs = _list_reference_files(ws.references_path)
    user_refs = _list_reference_files(_owner_references_dir(account_id))
    sanitized = sanitize_prefs_for_owner(
        prefs,
        shared_refs=shared_refs,
        user_refs=user_refs,
        user_refs_dir=_owner_references_dir(account_id),
    )
    store.set_reference_prefs(
        account_id,
        tab=sanitized.tab,
        preset_name=sanitized.preset_name,
        preset_library=sanitized.preset_library,
        youtube_url=sanitized.youtube_url,
        upload_filename=sanitized.upload_filename,
        source_youtube_url=sanitized.source_youtube_url,
        final_tp_protection=sanitized.final_tp_protection,
    )
    return sanitized


def _list_reference_files(references_dir: Path) -> list[str]:
    if not references_dir.is_dir():
        return []
    exts = {".wav", ".flac", ".mp3", ".aiff", ".aif"}
    return sorted(
        p.name
        for p in references_dir.iterdir()
        if p.is_file() and p.suffix.lower() in exts
    )


def _job_media_context(
    job: dict,
    *,
    identity: RequestIdentity | None = None,
    store: JobStore | None = None,
    spectrum_resolve: bool = True,
    t=None,
) -> dict[str, bool | str | None]:
    ws = _web_settings()
    retention_exempt = (
        retention_exempt_for_identity(identity, store)
        if identity is not None and store is not None
        else False
    )
    settings = resolve_settings()
    work = settings.work_dir
    audio_path = job.get("audio_path")
    mastered_path = job.get("mastered_path")
    audio_ok = media_exists(audio_path, job, work)
    mastered_ok = media_exists(mastered_path, job, work)
    had_paths = bool(audio_path or mastered_path)
    expired = job["status"] == "completed" and had_paths and not (audio_ok or mastered_ok)
    mastered_download_filename: str | None = None
    video_download_show = False
    video_download_filename: str | None = None
    if mastered_ok and mastered_path:
        mastered_download_filename = media_download_filename(
            job, Path(mastered_path)
        )
    if job_video_download_eligible(job, work) and (
        identity is None
        or video_download_allowed_for_identity(identity, store)
    ):
        video_download_show = True
        video_download_filename = video_remastered_download_filename(job)
    if expired:
        unavailable_message = media_unavailable_message(
            job, retention_days=ws.job_retention_days
        )
        if t is not None:
            unavailable_message = localized_retention_message(
                job, retention_days=ws.job_retention_days, t=t
            )
    else:
        unavailable_message = (
            localized_retention_message(
                job, retention_days=ws.job_retention_days, t=t
            )
            if t is not None
            else RETENTION_MESSAGE
        )

    remaster_volume_of_original_line: str | None = None
    remaster_volume_percent: int | None = None
    if audio_ok and mastered_ok:
        from remastered.web.job_loudness_metrics import resolve_remaster_volume_of_original

        remaster_volume_percent, remaster_volume_of_original_line = (
            resolve_remaster_volume_of_original(
                job,
                store=store,
                work_dir=work,
                ffmpeg_path=settings.ffmpeg_path,
            )
        )
        if t is not None:
            remaster_volume_of_original_line = localized_remaster_volume_line(
                remaster_volume_percent, t
            )

    spectrum_comparison: dict | None = None
    if audio_ok and mastered_ok and job.get("status") == "completed":
        from remastered.web.job_spectrum import (
            parse_stored_spectrum,
            resolve_spectrum_for_job,
            spectrum_has_level_data,
        )

        if spectrum_resolve:
            spectrum_comparison = resolve_spectrum_for_job(
                job,
                store=store,
                work_dir=work,
                ffmpeg_path=settings.ffmpeg_path,
            )
        else:
            cached = parse_stored_spectrum(job.get("spectrum_comparison_json"))
            if cached is not None and spectrum_has_level_data(cached):
                spectrum_comparison = cached

    return {
        "audio_ok": audio_ok,
        "mastered_ok": mastered_ok,
        "ab_compare_ok": audio_ok and mastered_ok,
        "files_expired": expired,
        "retention_message": unavailable_message,
        "mastered_download_filename": mastered_download_filename,
        "video_download_show": video_download_show,
        "video_download_filename": video_download_filename,
        "rights_notice_short": (
            localized_rights_notice_short(
                ws.job_retention_days, retention_exempt=retention_exempt, t=t
            )
            if t is not None
            else rights_notice_short(
                ws.job_retention_days, retention_exempt=retention_exempt
            )
        ),
        "remaster_volume_of_original_line": remaster_volume_of_original_line,
        "remaster_volume_percent": remaster_volume_percent,
        "spectrum_comparison": spectrum_comparison,
    }


def _job_page_media_feedback_context(
    job: dict,
    *,
    identity: RequestIdentity,
    store: JobStore,
    spectrum_resolve: bool = True,
    t=None,
) -> dict:
    media_ctx = _job_media_context(
        job,
        identity=identity,
        store=store,
        spectrum_resolve=spectrum_resolve,
        t=t,
    )
    feedback_ctx = job_feedback_template_context(
        job,
        identity=identity,
        store=store,
        audio_ok=bool(media_ctx["audio_ok"]),
        mastered_ok=bool(media_ctx["mastered_ok"]),
    )
    return {**media_ctx, **feedback_ctx}


def _require_admin_visibility(
    identity: RequestIdentity,
    store: JobStore,
) -> None:
    if not video_download_allowed_for_identity(identity, store):
        raise HTTPException(
            status_code=403,
            detail="This page is not available for your account.",
        )


def _owner_references_dir(owner_id: str) -> Path:
    settings = resolve_settings()
    path = settings.work_dir / "users" / owner_id / "references"
    path.mkdir(parents=True, exist_ok=True)
    return path


@fastapi_application.get("/api/reference-prefs")
def get_reference_prefs_api(
    identity: RequestIdentity = Depends(require_account),
    store: JobStore = Depends(get_store),
) -> JSONResponse:
    ws = _web_settings()
    prefs = _reference_prefs_for_identity(identity, store, ws)
    return JSONResponse(prefs or {})


@fastapi_application.put("/api/reference-prefs")
async def put_reference_prefs_api(
    request: Request,
    identity: RequestIdentity = Depends(require_account),
    store: JobStore = Depends(get_store),
) -> JSONResponse:
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON.") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON.")
    prefs = ReferencePrefs.from_client_dict(body)
    if not prefs:
        raise HTTPException(status_code=400, detail="Invalid reference preferences.")
    ws = _web_settings()
    assert identity.account_id
    existing = prefs_from_store_row(store.get_reference_prefs(identity.account_id))
    merged = merge_client_prefs(existing, prefs)
    saved = _save_reference_prefs(store, identity.account_id, merged, ws)
    return JSONResponse(saved.to_client_dict())


@fastapi_application.post("/api/reference-upload")
async def reference_upload_api(
    identity: RequestIdentity = Depends(require_account),
    reference_upload: UploadFile | None = File(None),
    store: JobStore = Depends(get_store),
) -> JSONResponse:
    if not reference_upload or not reference_upload.filename:
        raise HTTPException(status_code=400, detail=CHOOSE_REFERENCE_FILE)
    assert identity.account_id
    owner_ref_dir = _owner_references_dir(identity.account_id)
    safe_name = Path(reference_upload.filename).name
    dest = owner_ref_dir / safe_name
    body = await reference_upload.read()

    def _write_upload() -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)

    await run_in_threadpool(_write_upload)
    ws = _web_settings()
    existing = prefs_from_store_row(store.get_reference_prefs(identity.account_id))
    merged = with_active_tab(
        existing,
        "upload",
        upload_filename=safe_name,
    )
    saved = _save_reference_prefs(store, identity.account_id, merged, ws)
    return JSONResponse(
        {"uploadFilename": safe_name, "prefs": saved.to_client_dict()}
    )


@fastapi_application.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    if exc.status_code == 429:
        return HTMLResponse(
            f"<h1>429</h1><p>{exc.detail}</p><p><a href='/'>Back to home</a></p>",
            status_code=429,
        )
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


def _enrich_job(job: dict, store: JobStore, *, t=None) -> dict:
    data = enrich_job_ui(job, store=store)
    if t is not None:
        localize_enriched_job(data, job=job, store=store, t=t)
    else:
        data["status_display"] = job_status_display(job, store)
    return data


def _privacy_template_context(
    identity: RequestIdentity | None = None,
    store: JobStore | None = None,
) -> dict[str, int | str | bool]:
    ws = _web_settings()
    retention_exempt = (
        retention_exempt_for_identity(identity, store)
        if identity is not None and store is not None
        else False
    )
    return {
        "privacy_retention_days": ws.job_retention_days,
        "privacy_notice": PRIVACY_NOTICE,
        "privacy_updated": "2026-10-24",
        "retention_exempt": retention_exempt,
    }


def _opensource_template_context() -> dict[str, str]:
    return {"opensource_updated": "2026-10-26"}


def _auth_template_context(identity: RequestIdentity) -> dict:
    if identity.account_id:
        email = identity.login_id or ""
        return {
            "auth_user": {
                "id": identity.account_id,
                "email_display": format_account_email_display(email),
                "email_full": email,
            }
        }
    return {"auth_user": None}


def _dashboard_context(
    request: Request,
    identity: RequestIdentity,
    store: JobStore,
) -> dict:
    ws = _web_settings()
    t = t_from_request(request)
    jobs_raw, jobs_has_more = store.list_jobs_for_access_page(
        account_id=identity.account_id,
        anon_id=identity.anon_id,
        limit=JOBS_LIST_PAGE_SIZE,
    )
    jobs = [_enrich_job(j, store, t=t) for j in jobs_raw]
    enrich_jobs_list_feedback(jobs, identity=identity, store=store)
    jobs_next_cursor = None
    if jobs_has_more and jobs_raw:
        last = jobs_raw[-1]
        jobs_next_cursor = {"created_at": last["created_at"], "id": last["id"]}
    owner_id = identity.job_owner_id
    shared_refs = _list_reference_files(ws.references_path)
    user_refs = _list_reference_files(_owner_references_dir(owner_id))
    return {
        "jobs": jobs,
        "jobs_has_more": jobs_has_more,
        "jobs_next_cursor": jobs_next_cursor,
        "shared_references": shared_refs,
        "user_references": user_refs,
        "reference_options": build_reference_options(shared_refs, user_refs),
        "reference_prefs": _reference_prefs_for_identity(identity, store, ws),
        "stage_labels": {
            "download": t("progress.stage.download"),
            "master": t("progress.stage.mastering"),
        },
        "rights_notice_lines": localized_rights_notice_lines(
            ws.job_retention_days,
            retention_exempt=retention_exempt_for_identity(identity, store),
            t=t,
        ),
        "rights_notice_short": localized_rights_notice_short(
            ws.job_retention_days,
            retention_exempt=retention_exempt_for_identity(identity, store),
            t=t,
        ),
        "home_demo_samples": resolve_home_demo_samples(),
        "limits": ws,
        **_auth_template_context(identity),
        **_privacy_template_context(identity, store),
    }


def _render_job_list_items_html(jobs: list[dict], *, t=None, locale: str = "en") -> str:
    from remastered.web.locale import DEFAULT_LOCALE, Translator

    if t is None:
        tr = Translator(DEFAULT_LOCALE)
        t = tr.t
        locale = tr.locale
    return templates.get_template("partials/job_list_items.html").render(
        jobs=jobs,
        job_display_title=job_display_title,
        t=t,
        locale=locale,
    )


register_auth_routes(fastapi_application, templates, PRIVACY_NOTICE)
register_locale_routes(fastapi_application)


@fastapi_application.get("/", response_class=HTMLResponse)
def home(
    request: Request,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> HTMLResponse:
    ws = _web_settings()
    ctx = _dashboard_context(request, identity, store)
    _merge_seo_context(
        request,
        ctx,
        path="/",
        title="Remastered — Home",
        description=SITE_DESCRIPTION,
        json_ld=home_json_ld(ws),
    )
    return templates.TemplateResponse(request, "index.html", ctx)


@fastapi_application.get("/dashboard", response_class=HTMLResponse)
def dashboard_redirect() -> RedirectResponse:
    return RedirectResponse("/", status_code=303)


@fastapi_application.get("/api/jobs/list")
async def jobs_list_page_api(
    request: Request,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
    before_created_at: str | None = None,
    before_id: str | None = None,
) -> JSONResponse:
    if (before_created_at is None) != (before_id is None):
        raise HTTPException(
            status_code=400,
            detail="before_created_at and before_id must be provided together.",
        )

    def _fetch() -> tuple[list[dict], bool]:
        return store.list_jobs_for_access_page(
            account_id=identity.account_id,
            anon_id=identity.anon_id,
            limit=JOBS_LIST_PAGE_SIZE,
            before_created_at=before_created_at,
            before_id=before_id,
        )

    jobs_raw, has_more = await run_in_threadpool(_fetch)
    t = t_from_request(request)
    enriched = [_enrich_job(j, store, t=t) for j in jobs_raw]
    enrich_jobs_list_feedback(enriched, identity=identity, store=store)
    next_cursor = None
    if has_more and jobs_raw:
        last = jobs_raw[-1]
        next_cursor = {"created_at": last["created_at"], "id": last["id"]}

    tr = translator_from_request(request)

    def _render() -> str:
        return _render_job_list_items_html(enriched, t=tr.t, locale=tr.locale)

    html = await run_in_threadpool(_render)
    return JSONResponse(
        {
            "html": html,
            "has_more": has_more,
            "next_cursor": next_cursor,
        }
    )


@fastapi_application.post("/jobs")
async def create_job(
    request: Request,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
    worker: JobWorker = Depends(get_worker),
    youtube_url: str = Form(...),
    reference_name: str = Form(""),
    reference_source: str = Form("preset"),
    reference_library: str = Form("shared"),
    reference_upload: UploadFile | None = File(None),
    reference_youtube_url: str = Form(""),
    reference_youtube_title: str = Form(""),
    reference_saved_upload: str = Form(""),
    reference_from_job_id: str = Form(""),
    stereo_width_mode: str = Form(DEFAULT_STEREO_WIDTH_MODE),
    final_tp_protection: str = Form("on"),
    keep_source_treble_above_reference_cutoff: str = Form("on"),
) -> RedirectResponse:
    ip = client_ip(request)
    ws = _web_settings()
    reference_path: Path | str | None = None
    reference_source_type = "preset"
    ref_youtube_url: str | None = None
    ref_video_id: str | None = None
    ref_youtube_title: str | None = (reference_youtube_title or "").strip() or None
    owner_id = identity.job_owner_id
    owner_ref_dir = _owner_references_dir(owner_id)

    youtube_url = normalize_youtube_url(youtube_url)

    mode = (reference_source or "preset").strip().lower()
    if mode not in REFERENCE_SOURCE_MODES:
        mode = "preset"

    saved_upload_name = ""
    settings = resolve_settings()
    work_dir = settings.work_dir
    if mode == "upload":
        from_job_id = (reference_from_job_id or "").strip()
        if from_job_id:
            prior = store.get_job_for_access(
                from_job_id,
                account_id=identity.account_id,
                anon_id=identity.anon_id,
            )
            if not prior or (prior.get("reference_source_type") or "").strip() != "upload":
                raise HTTPException(status_code=400, detail=CHOOSE_REFERENCE_FILE)
            snap = Path(prior.get("reference_path") or "")
            if not is_job_upload_reference_snapshot(snap, prior, work_dir) or not snap.is_file():
                raise HTTPException(status_code=400, detail=CHOOSE_REFERENCE_FILE)
            reference_path = snap
            reference_source_type = "upload"
            saved_upload_name = snap.name
        elif reference_upload and reference_upload.filename:
            safe_name = Path(reference_upload.filename).name
            dest = owner_ref_dir / safe_name
            body = await reference_upload.read()

            def _write_upload() -> None:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(body)

            await run_in_threadpool(_write_upload)
            reference_path = dest
            reference_source_type = "upload"
            saved_upload_name = safe_name
        elif reference_saved_upload.strip() and identity.account_id:
            safe_name = Path(reference_saved_upload).name
            dest = owner_ref_dir / safe_name
            if dest.is_file():
                reference_path = dest
                reference_source_type = "upload"
                saved_upload_name = safe_name
            else:
                raise HTTPException(status_code=400, detail=CHOOSE_REFERENCE_FILE)
        else:
            raise HTTPException(status_code=400, detail=CHOOSE_REFERENCE_FILE)
    elif mode == "youtube":
        ref_url_raw = (reference_youtube_url or "").strip()
        if not ref_url_raw:
            raise HTTPException(status_code=400, detail=ENTER_REFERENCE_YOUTUBE_URL)
        try:
            ref_youtube_url, ref_video_id = parse_reference_youtube_url(ref_url_raw)
            ensure_reference_differs_from_source(youtube_url, ref_youtube_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        reference_path = youtube_reference_path_key(ref_video_id)
        reference_source_type = "youtube"
        if not ref_youtube_title:
            meta = await run_in_threadpool(try_fetch_youtube_video_meta, ref_youtube_url)
            if meta:
                ref_youtube_title = meta.title
    else:
        name = Path(reference_name).name
        if name:
            if reference_library == "user":
                candidate = owner_ref_dir / name
            else:
                candidate = ws.references_path / name
            if candidate.is_file():
                reference_path = candidate
        if reference_path is None:
            raise HTTPException(status_code=400, detail=SELECT_PRESET_REFERENCE)
    duplicate_id = await run_in_threadpool(
        partial(
            store.find_recent_duplicate_job,
            owner_id,
            youtube_url,
            str(reference_path),
            within_seconds=ws.duplicate_job_window_seconds,
        )
    )
    if duplicate_id:
        return RedirectResponse(f"/jobs/{duplicate_id}", status_code=303)

    if stereo_width_mode not in VALID_STEREO_WIDTH_MODES:
        stereo_width_mode = DEFAULT_STEREO_WIDTH_MODE

    wants_tp = (final_tp_protection or "").strip().lower() not in ("", "0", "false", "off", "no")
    wants_treble_hold = (keep_source_treble_above_reference_cutoff or "").strip().lower() not in (
        "",
        "0",
        "false",
        "off",
        "no",
    )

    job_id = store.create_job(
        user_id=owner_id,
        youtube_url=youtube_url,
        reference_path=str(reference_path),
        title=None,
        description="",
        privacy="private",
        upload_enabled=False,
        client_ip=ip,
        stereo_width_mode=stereo_width_mode,
        reference_source_type=reference_source_type,
        reference_youtube_url=ref_youtube_url,
        reference_video_id=ref_video_id,
        reference_youtube_title=ref_youtube_title,
        final_tp_protection=wants_tp,
        keep_source_treble_above_reference_cutoff=wants_treble_hold,
    )
    if reference_source_type == "upload" and reference_path is not None:
        snap_path = await run_in_threadpool(
            snapshot_upload_reference_for_job,
            work_dir,
            owner_id,
            job_id,
            Path(reference_path),
        )
        store.update_job(job_id, reference_path=str(snap_path))
    store.append_log(job_id, "Job added to the queue.")
    worker.enqueue(job_id)
    if identity.account_id:
        existing = prefs_from_store_row(store.get_reference_prefs(identity.account_id))
        if mode == "preset":
            merged = with_active_tab(
                existing,
                "preset",
                preset_name=Path(reference_name).name if reference_name else "",
                preset_library=reference_library or "shared",
            )
        elif mode == "youtube":
            merged = with_active_tab(
                existing,
                "youtube",
                youtube_url=(reference_youtube_url or "").strip(),
            )
        else:
            merged = with_active_tab(
                existing,
                "upload",
                upload_filename=saved_upload_name,
            )
        merged = with_active_tab(
            merged,
            merged.tab,
            source_youtube_url=youtube_url,
            final_tp_protection=wants_tp,
        )
        _save_reference_prefs(store, identity.account_id, merged, ws)
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


@fastapi_application.get("/api/jobs/{job_id}/retry-form")
async def job_retry_form_api(
    job_id: str,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> JSONResponse:
    job = await run_in_threadpool(
        store.get_job_for_access,
        job_id,
        account_id=identity.account_id,
        anon_id=identity.anon_id,
    )
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    ws = _web_settings()
    owner_id = identity.job_owner_id

    def _build() -> dict:
        shared_refs = _list_reference_files(ws.references_path)
        user_refs = _list_reference_files(_owner_references_dir(owner_id))
        work_dir = resolve_settings().work_dir
        return build_job_retry_form_payload(
            job,
            shared_refs=shared_refs,
            user_refs=user_refs,
            user_refs_dir=_owner_references_dir(owner_id),
            work_dir=work_dir,
            ws=ws,
        )

    return JSONResponse(await run_in_threadpool(_build))


async def _delete_job_for_identity(
    job_id: str,
    identity: RequestIdentity,
    store: JobStore,
) -> JSONResponse:
    job = await run_in_threadpool(
        store.get_job_for_access,
        job_id,
        account_id=identity.account_id,
        anon_id=identity.anon_id,
    )
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    settings = resolve_settings()
    work_dir = settings.work_dir

    def _delete() -> bool:
        return remove_job_record_and_media(store, job, work_dir)

    removed = await run_in_threadpool(_delete)
    if not removed:
        raise HTTPException(status_code=404, detail="Job not found.")
    mgr = get_video_build_manager()
    if mgr:
        mgr.discard_job(job_id)
    return JSONResponse({"ok": True})


VIDEO_DOWNLOAD_FORBIDDEN = "Video download is not available for your account."


def _require_video_download_access(
    identity: RequestIdentity,
    store: JobStore,
) -> None:
    if not identity.account_id:
        raise HTTPException(status_code=401, detail=DOWNLOAD_REQUIRES_SIGN_IN)
    if not video_download_allowed_for_identity(identity, store):
        raise HTTPException(status_code=403, detail=VIDEO_DOWNLOAD_FORBIDDEN)


@fastapi_application.post("/api/jobs/{job_id}/video-download")
async def start_job_video_download(
    job_id: str,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> JSONResponse:
    _require_video_download_access(identity, store)
    job = await run_in_threadpool(
        store.get_job_for_access,
        job_id,
        account_id=identity.account_id,
        anon_id=identity.anon_id,
    )
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    mgr = get_video_build_manager()
    if not mgr:
        raise HTTPException(status_code=503, detail="Video download is unavailable.")
    if not job_video_download_eligible(job, resolve_settings().work_dir):
        raise HTTPException(status_code=400, detail="Video download is not available for this job.")

    def _start() -> dict:
        return mgr.start_build(job)

    payload = await run_in_threadpool(_start)
    return JSONResponse(payload)


@fastapi_application.get("/api/jobs/{job_id}/video-download")
async def job_video_download_status(
    job_id: str,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> JSONResponse:
    if not identity.account_id:
        raise HTTPException(status_code=401, detail=DOWNLOAD_REQUIRES_SIGN_IN)
    if not video_download_allowed_for_identity(identity, store):
        raise HTTPException(status_code=403, detail=VIDEO_DOWNLOAD_FORBIDDEN)
    job = await run_in_threadpool(
        store.get_job_for_access,
        job_id,
        account_id=identity.account_id,
        anon_id=identity.anon_id,
    )
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    mgr = get_video_build_manager()
    if not mgr:
        raise HTTPException(status_code=503, detail="Video download is unavailable.")

    def _status() -> dict:
        return mgr.status_payload(job)

    payload = await run_in_threadpool(_status)
    return JSONResponse(payload)


@fastapi_application.delete("/api/jobs/{job_id}")
async def delete_job_api(
    job_id: str,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> JSONResponse:
    return await _delete_job_for_identity(job_id, identity, store)


@fastapi_application.post("/api/jobs/{job_id}/delete")
async def delete_job_post_api(
    job_id: str,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> JSONResponse:
    """POST alias for environments that block HTTP DELETE."""
    return await _delete_job_for_identity(job_id, identity, store)


@fastapi_application.post("/api/jobs/{job_id}/remove")
async def delete_job_remove_post_api(
    job_id: str,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> JSONResponse:
    """POST without a ``/delete`` URL segment (some privacy extensions block that path)."""
    return await _delete_job_for_identity(job_id, identity, store)


@fastapi_application.get("/api/jobs/{job_id}/spectrum-comparison")
def job_spectrum_comparison_api(
    job_id: str,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> JSONResponse:
    job = store.get_job_for_access(
        job_id,
        account_id=identity.account_id,
        anon_id=identity.anon_id,
    )
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.get("status") != "completed":
        raise HTTPException(status_code=404, detail="Spectrum not available.")
    settings = resolve_settings()
    from remastered.web.job_spectrum import resolve_spectrum_for_job

    payload = resolve_spectrum_for_job(
        job,
        store=store,
        work_dir=settings.work_dir,
        ffmpeg_path=settings.ffmpeg_path,
    )
    if not payload:
        raise HTTPException(status_code=404, detail="Spectrum not available.")
    return JSONResponse(payload)


@fastapi_application.post("/api/jobs/{job_id}/feedback")
async def post_job_feedback_api(
    job_id: str,
    request: Request,
    identity: RequestIdentity = Depends(require_account),
    store: JobStore = Depends(get_store),
) -> JSONResponse:
    try:
        body = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=400,
            detail="Could not read your feedback. Try again.",
        ) from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid feedback request.")
    # ``"rating": null`` clears the user's vote (no selection).
    rating: int | None
    if "rating" in body and body["rating"] is None:
        rating = None
    else:
        try:
            rating = int(body.get("rating"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail="Invalid feedback request."
            ) from exc
        if rating not in (1, -1):
            raise HTTPException(status_code=400, detail="Invalid feedback request.")

    job = await run_in_threadpool(
        store.get_job_for_access,
        job_id,
        account_id=identity.account_id,
        anon_id=identity.anon_id,
    )
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    if (job.get("status") or "") != "completed":
        raise HTTPException(
            status_code=400,
            detail="Feedback is only available for completed jobs.",
        )
    media = _job_media_context(job, identity=identity, store=store)
    if not (media["audio_ok"] or media["mastered_ok"]):
        raise HTTPException(
            status_code=400,
            detail="Feedback is not available for this job.",
        )

    def _apply() -> dict:
        if rating is None:
            return store.clear_job_feedback(job_id, identity.account_id)
        return store.apply_job_feedback(job_id, identity.account_id, rating)

    try:
        payload = await run_in_threadpool(_apply)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid feedback request.") from exc
    return JSONResponse(payload)


@fastapi_application.put("/api/jobs/{job_id}/memo")
async def put_job_memo_api(
    job_id: str,
    request: Request,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> JSONResponse:
    try:
        body = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=400,
            detail=MEMO_SAVE_FAILED_MESSAGE,
        ) from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail=MEMO_INVALID_BODY_MESSAGE)

    job = await run_in_threadpool(
        store.get_job_for_access,
        job_id,
        account_id=identity.account_id,
        anon_id=identity.anon_id,
    )
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")

    memo, err = normalize_job_memo(body.get("memo"))
    if err:
        raise HTTPException(status_code=400, detail=err)

    def _save() -> str:
        store.update_job(job_id, memo=memo)
        return memo or ""

    try:
        saved = await run_in_threadpool(_save)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=MEMO_SAVE_FAILED_MESSAGE) from exc
    return JSONResponse({"memo": saved})


@fastapi_application.get("/admin/feedback", response_class=HTMLResponse)
def admin_job_feedback_list(
    request: Request,
    identity: RequestIdentity = Depends(require_account),
    store: JobStore = Depends(get_store),
) -> HTMLResponse:
    _require_admin_visibility(identity, store)

    def _load() -> list[dict]:
        rows = store.list_job_feedback_admin()
        return enrich_feedback_rows_for_admin(rows, store)

    feedback_rows = _load()
    return templates.TemplateResponse(
        request,
        "admin_job_feedback.html",
        {
            "feedback_rows": feedback_rows,
            **_auth_template_context(identity),
        },
    )


@fastapi_application.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_detail(
    request: Request,
    job_id: str,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> HTMLResponse:
    job = store.get_job_for_access(
        job_id,
        account_id=identity.account_id,
        anon_id=identity.anon_id,
    )
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    t = t_from_request(request)
    logs = prepare_localized_job_logs(prepare_job_logs(store.get_logs(job_id)), t)
    page_ctx = _job_page_media_feedback_context(
        job, identity=identity, store=store, t=t
    )
    return templates.TemplateResponse(
        request,
        "job_detail.html",
        {
            "job": _enrich_job(job, store, t=t),
            "logs": logs,
            "stage_labels": {
                "download": t("progress.stage.download"),
                "master": t("progress.stage.mastering"),
            },
            "stages": WEB_STAGES,
            **_auth_template_context(identity),
            **page_ctx,
            **_privacy_template_context(identity, store),
        },
    )


@fastapi_application.get("/jobs/{job_id}/panel", response_class=HTMLResponse)
def job_panel(
    request: Request,
    job_id: str,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> HTMLResponse:
    job = store.get_job_for_access(
        job_id,
        account_id=identity.account_id,
        anon_id=identity.anon_id,
    )
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    t = t_from_request(request)
    logs = prepare_localized_job_logs(prepare_job_logs(store.get_logs(job_id)), t)
    page_ctx = _job_page_media_feedback_context(
        job,
        identity=identity,
        store=store,
        spectrum_resolve=False,
        t=t,
    )
    ctx = {
        "job": _enrich_job(job, store, t=t),
        "logs": logs,
        "stage_labels": {
            "download": t("progress.stage.download"),
            "master": t("progress.stage.mastering"),
        },
        "stages": WEB_STAGES,
        **page_ctx,
        **_auth_template_context(identity),
        **_privacy_template_context(identity, store),
    }
    # HTMX: 286 stops hx-trigger polling (see htmx.org/docs/#polling)
    status_code = 286 if job["status"] in TERMINAL_JOB_STATUSES else status.HTTP_200_OK
    return templates.TemplateResponse(
        request,
        "partials/job_panel_poll.html",
        ctx,
        status_code=status_code,
    )


@fastapi_application.get("/jobs/{job_id}/spectrum-panel", response_class=HTMLResponse)
def job_spectrum_panel(
    request: Request,
    job_id: str,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> HTMLResponse:
    """HTML fragment for the spectrum card (lazy compute on first successful load)."""
    job = store.get_job_for_access(
        job_id,
        account_id=identity.account_id,
        anon_id=identity.anon_id,
    )
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    t = t_from_request(request)
    page_ctx = _job_page_media_feedback_context(
        job,
        identity=identity,
        store=store,
        spectrum_resolve=True,
        t=t,
    )
    if job.get("status") != "completed" or not page_ctx.get("ab_compare_ok"):
        raise HTTPException(status_code=404, detail="Spectrum not available.")
    if not page_ctx.get("spectrum_comparison"):
        raise HTTPException(status_code=404, detail="Spectrum not available.")
    return templates.TemplateResponse(
        request,
        "partials/job_spectrum.html",
        {
            "job": _enrich_job(job, store, t=t),
            **page_ctx,
        },
    )


@fastapi_application.get("/media/thumb/{video_id}.jpg")
async def youtube_thumb_image(video_id: str) -> Response:
    """Cached YouTube thumbnail (same-origin for job list and previews)."""
    vid = (video_id or "").strip()
    if not is_valid_youtube_video_id(vid):
        raise HTTPException(status_code=404, detail="Invalid video id.")
    settings = resolve_settings()
    work_dir = settings.work_dir

    def _serve() -> Response:
        path = thumb_cache_path(work_dir, vid)
        if path.is_file() and path.stat().st_size > 0:
            return FileResponse(
                path,
                media_type="image/jpeg",
                headers={"Cache-Control": THUMB_CACHE_CONTROL},
            )
        if ensure_thumb_cached(work_dir, vid) and path.is_file():
            return FileResponse(
                path,
                media_type="image/jpeg",
                headers={"Cache-Control": THUMB_CACHE_CONTROL},
            )
        return Response(
            content=THUMB_PLACEHOLDER_SVG,
            media_type="image/svg+xml",
            headers={"Cache-Control": PLACEHOLDER_CACHE_CONTROL},
        )

    return await run_in_threadpool(_serve)


@fastapi_application.get("/media/{job_id}/{kind}")
async def media_file(
    request: Request,
    job_id: str,
    kind: str,
    download: int | None = None,
    identity: RequestIdentity = Depends(require_identity),
    store: JobStore = Depends(get_store),
) -> Response:
    job = await run_in_threadpool(
        store.get_job_for_access,
        job_id,
        account_id=identity.account_id,
        anon_id=identity.anon_id,
    )
    if not job:
        raise HTTPException(status_code=404, detail=RETENTION_MESSAGE)
    settings = resolve_settings()
    work_dir = settings.work_dir
    want_download = bool(download)

    if want_download and kind in ("mastered", "video") and not identity.account_id:
        if request_prefers_auth_redirect(request):
            return RedirectResponse(
                signup_url(f"/jobs/{job_id}"),
                status_code=303,
            )
        raise HTTPException(status_code=401, detail=DOWNLOAD_REQUIRES_SIGN_IN)

    if kind == "video":
        if not identity.account_id:
            if request_prefers_auth_redirect(request):
                return RedirectResponse(
                    signup_url(f"/jobs/{job_id}"),
                    status_code=303,
                )
            raise HTTPException(status_code=401, detail=DOWNLOAD_REQUIRES_SIGN_IN)
        if not video_download_allowed_for_identity(identity, store):
            raise HTTPException(status_code=403, detail=VIDEO_DOWNLOAD_FORBIDDEN)
        if not job_video_download_eligible(job, work_dir):
            raise HTTPException(status_code=404, detail=RETENTION_MESSAGE)

        def _resolve_video() -> Path:
            path = built_video_path(job, work_dir)
            if not path.is_file() or not mp4_top_level_has_moov(path):
                raise HTTPException(
                    status_code=404,
                    detail="Video is not ready. Start a download from the job page.",
                )
            storage_owner = job_media_storage_owner_id(job, work_dir)
            user_root = (work_dir / "users" / storage_owner).resolve()
            resolved = path.resolve()
            try:
                resolved.relative_to(user_root)
            except ValueError:
                raise HTTPException(status_code=404, detail=RETENTION_MESSAGE)
            return resolved

        path = await run_in_threadpool(_resolve_video)
        mgr = get_video_build_manager()
        if mgr and want_download:
            mgr.note_download_served(job)
        return media_file_response(path, kind, download=want_download, job=job)

    def _resolve() -> Path:
        return resolve_job_media_path(
            job,
            kind,
            work_dir=work_dir,
            download=want_download,
        )

    path = await run_in_threadpool(_resolve)
    return media_file_response(path, kind, download=want_download, job=job)


app = mount_health_router(fastapi_application)


def create_app() -> FastAPI:
    return fastapi_application
