from __future__ import annotations

from collections.abc import Callable
from typing import Any

from remastered.web.db import JobStore
from remastered.web.job_queue import STATUS_LABELS, job_status_display as _job_status_display
from remastered.web.job_user_messages import (
    MSG_INTERNAL,
    MSG_MATCHERING,
    MSG_PLAYBACK,
    MSG_REFERENCE_DOWNLOAD,
    MSG_REFERENCE_FILE,
    MSG_SOURCE_DOWNLOAD,
    MSG_TP_MEASURE,
    MSG_TP_SAVE,
    MSG_TP_VERIFY,
    MSG_VALIDATION,
    classify_failure_message,
    sanitize_log_message,
)
from remastered.web.locale import Translator
from remastered.web.media import FILES_MISSING_MESSAGE, RETENTION_MESSAGE
from remastered.web.processing_stage import pipeline_steps_for_job as _pipeline_steps_for_job
_MSG_TO_KEY = {
    MSG_TP_SAVE: "error.tp_save",
    MSG_TP_VERIFY: "error.tp_verify",
    MSG_TP_MEASURE: "error.tp_measure",
    MSG_MATCHERING: "error.matchering",
    MSG_SOURCE_DOWNLOAD: "error.source_download",
    MSG_REFERENCE_DOWNLOAD: "error.reference_download",
    MSG_REFERENCE_FILE: "error.reference_file",
    MSG_PLAYBACK: "error.playback",
    MSG_INTERNAL: "error.internal",
    MSG_VALIDATION: "error.validation",
}

_AUTH_MSG_TO_KEY = {
    "This email is already registered.": "auth.error.email_registered",
    "Invalid email or password.": "auth.error.invalid_credentials",
    "Verification code must be 6 digits.": "auth.error.code_digits",
    "Verification code not found or expired.": "auth.error.code_missing",
    "Verification code has expired.": "auth.error.code_expired",
    "Incorrect verification code.": "auth.error.code_incorrect",
    "Passwords do not match.": "auth.error.password_mismatch",
}

_LOG_PREFIX_TO_KEY: tuple[tuple[str, str], ...] = (
    ("Job added to the queue.", "log.queued"),
    ("Downloading YouTube audio", "log.downloading_source"),
    ("Download complete:", "log.download_complete"),
    ("Running matchering", "log.matchering"),
    ("Master WAV:", "log.master_wav"),
    ("Mastering complete.", "log.mastering_complete"),
    ("Downloading reference audio", "log.downloading_reference"),
    ("Using cached reference audio:", "log.reference_cached"),
    ("True-peak protection:", "log.tp_protection"),
    ("Reference treble is cut off", "log.treble_cutoff"),
    ("No reference cutoff detected", "log.no_treble_cutoff"),
    ("Job re-queued after the server restarted", "log.requeued"),
    ("Playback file preparation failed", "log.playback_failed"),
)


def translate_auth_message(message: str | None, t: Callable[..., str]) -> str | None:
    if not message:
        return message
    key = _AUTH_MSG_TO_KEY.get(message.strip())
    if key:
        return t(key)
    if "You can request another code in" in message:
        import re

        m = re.search(r"(\d+)\s+seconds", message)
        if m:
            return t("auth.error.resend_wait", seconds=m.group(1))
    return message


def localize_failure_message(
    msg: str,
    t: Callable[..., str],
) -> str:
    key = _MSG_TO_KEY.get(msg)
    return t(key) if key else msg


def localize_log_message(message: str, t: Callable[..., str]) -> str:
    safe = sanitize_log_message(message)
    if safe == "An internal error occurred. Try again.":
        return t("log.internal_error")
    if safe == "Playback file preparation failed (original).":
        return t("log.playback_failed_original")
    if safe == "Playback file preparation failed (mastered).":
        return t("log.playback_failed_mastered")
    for prefix, key in _LOG_PREFIX_TO_KEY:
        if safe.startswith(prefix):
            suffix = safe[len(prefix) :].strip()
            base = t(key)
            return f"{base} {suffix}".strip() if suffix else base
    safe_msg, _ = classify_failure_message(safe)
    return localize_failure_message(safe_msg, t) if safe_msg != safe else safe


def prepare_localized_job_logs(
    logs: list[dict[str, str]],
    t: Callable[..., str],
) -> list[dict[str, str]]:
    return [
        {**line, "message": localize_log_message(line.get("message", ""), t)}
        for line in logs
    ]


def localized_rights_notice_short(
    days: int,
    *,
    retention_exempt: bool,
    t: Callable[..., str],
) -> str:
    if retention_exempt:
        return t("rights.short.exempt")
    return t("rights.short.days", days=days)


def localized_rights_notice_lines(
    days: int,
    *,
    retention_exempt: bool,
    t: Callable[..., str],
) -> list[str]:
    line3 = (
        t("rights.line3.exempt")
        if retention_exempt
        else t("rights.line3.days", days=days)
    )
    return [t("rights.line1"), t("rights.line2"), line3]


def localized_job_status_display(
    job: dict[str, Any],
    store: JobStore,
    t: Callable[..., str],
) -> str:
    status = job.get("status") or ""
    label = t(f"status.{status}") if status in STATUS_LABELS else status
    if status == "pending":
        position = store.queue_position(job["id"])
        if position > 0:
            return t("status.queued_position", position=position)
    return label


def localized_relative_time(created_at: str, t: Callable[..., str]) -> str:
    from datetime import datetime, timezone

    try:
        normalized = created_at.replace("Z", "+00:00")
        if "T" not in normalized and " " in normalized:
            normalized = normalized.replace(" ", "T", 1)
        if "+" not in normalized[-6:] and normalized[-1] != "Z":
            normalized += "+00:00"
        created = datetime.fromisoformat(normalized)
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return created_at[:16] if created_at else ""

    now = datetime.now(timezone.utc)
    delta = now - created.astimezone(timezone.utc)
    seconds = int(delta.total_seconds())
    if seconds < 60:
        return t("time.just_now")
    if seconds < 3600:
        return t("time.minutes_ago", n=seconds // 60)
    if seconds < 86400:
        return t("time.hours_ago", n=seconds // 3600)
    if seconds < 172800:
        return t("time.yesterday")
    return created.strftime("%Y-%m-%d %H:%M")


def localized_pipeline_steps(job: dict[str, Any], t: Callable[..., str]) -> list[dict[str, str]]:
    steps = _pipeline_steps_for_job(job)
    out: list[dict[str, str]] = []
    for step in steps:
        key = step["key"]
        label_key = f"pipeline.stage.{key}"
        out.append({**step, "label": t(label_key)})
    return out


def localized_progress_steps(job: dict[str, Any], t: Callable[..., str]) -> list[dict[str, str]]:
    from remastered.web.job_ui import job_progress_steps

    steps = job_progress_steps(job)
    label_keys = {
        "download": "progress.stage.download",
        "master": "progress.stage.mastering",
        "done": "progress.stage.done",
    }
    return [
        {**step, "label": t(label_keys.get(step["key"], step["label"]))}
        for step in steps
    ]


def localized_stereo_width_label(mode: str | None, t: Callable[..., str]) -> str:
    if mode == "preserve":
        return t("stereo_width.preserve")
    return t("stereo_width.follow_reference")


def localized_treble_hold_label(enabled: bool | None, t: Callable[..., str]) -> str:
    if enabled is False:
        return t("treble_hold.off")
    return t("treble_hold.on")


def localized_tp_protection_label(enabled: bool | None, t: Callable[..., str]) -> str:
    if enabled:
        return t("tp_protection.on")
    return t("tp_protection.off")


def localize_enriched_job(
    data: dict[str, Any],
    *,
    job: dict[str, Any],
    store: JobStore | None,
    t: Callable[..., str],
) -> dict[str, Any]:
    created = job.get("created_at") or ""
    data["relative_time"] = localized_relative_time(created, t)
    data["pipeline_steps"] = localized_pipeline_steps(job, t)
    stage_label = None
    if (job.get("status") or "") in ("pending", "running"):
        for step in data["pipeline_steps"]:
            if step["state"] == "running":
                stage_label = step["label"]
                break
    data["pipeline_stage_label"] = stage_label
    data["progress_steps"] = localized_progress_steps(job, t)
    if store:
        data["status_display"] = localized_job_status_display(job, store, t)
    data["stereo_width_label"] = localized_stereo_width_label(job.get("stereo_width_mode"), t)
    data["keep_source_treble_label"] = localized_treble_hold_label(
        job.get("keep_source_treble_above_reference_cutoff", True),
        t,
    )
    data["final_tp_protection_label"] = localized_tp_protection_label(
        job.get("final_tp_protection", True),
        t,
    )
    if data.get("error"):
        data["error"] = localize_failure_message(str(data["error"]), t)
    return data


def localized_retention_message(
    job: dict[str, Any],
    *,
    retention_days: int,
    t: Callable[..., str],
) -> str:
    from remastered.web.media import media_unavailable_message

    raw = media_unavailable_message(job, retention_days=retention_days)
    if raw == RETENTION_MESSAGE:
        return t("media.retention_unavailable", days=retention_days)
    if raw == FILES_MISSING_MESSAGE:
        return t("media.files_missing")
    return raw


def localized_remaster_volume_line(percent: int | None, t: Callable[..., str]) -> str | None:
    if percent is None:
        return None
    return t("player.volume_of_original", percent=percent)


def localized_attenuation_indicator(
    side: str,
    percent: int,
    t: Callable[..., str],
) -> str:
    side_label = t("player.side.original") if side == "original" else t("player.side.remastered")
    return t("player.volume_attenuation", side=side_label, percent=percent)


def translator_from_request(request) -> Translator:
    return getattr(request.state, "translator", Translator("en"))


def t_from_request(request) -> Callable[..., str]:
    return translator_from_request(request).t