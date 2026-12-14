"""YouTube Data API v3 calls: channel lookup and a resumable upload with publishAt."""
from __future__ import annotations

import json
import random
import time
from collections.abc import Callable
from pathlib import Path

import httplib2
from google.auth.exceptions import RefreshError, TransportError
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from . import auth, config
from .metadata import Metadata


class UploadError(Exception):
    pass


class QuotaExceeded(UploadError):
    """The project's daily API quota is used up: the rest has to wait until tomorrow."""


class UploadLimitExceeded(UploadError):
    """The channel hit its own daily upload limit."""


class AuthFailed(UploadError):
    """Token invalid or missing permissions: the channel needs to sign in again."""


class Cancelled(UploadError):
    pass


RETRIABLE_STATUS = {500, 502, 503, 504}
RETRIABLE_EXCEPTIONS = (httplib2.HttpLib2Error, OSError, TransportError)


def build_service(creds):
    return auth.build_api(creds, "youtube", "v3")


def get_channel(service) -> tuple[str, str]:
    """(channel_id, channel title) of the signed-in account."""
    resp = service.channels().list(part="snippet", mine=True).execute()
    items = resp.get("items") or []
    if not items:
        raise UploadError("This Google account has no YouTube channel.")
    return items[0]["id"], items[0]["snippet"]["title"]


def _error_info(e: HttpError) -> tuple[str, str]:
    try:
        err = json.loads(e.content.decode("utf-8"))["error"]
        reason = (err.get("errors") or [{}])[0].get("reason", "")
        return reason, err.get("message", str(e))
    except (ValueError, KeyError, AttributeError, TypeError):
        return "", str(e)


def _classify(e: HttpError) -> UploadError:
    reason, message = _error_info(e)
    status = e.resp.status
    if reason in ("quotaExceeded", "dailyLimitExceeded"):
        return QuotaExceeded("Daily YouTube API quota exhausted: upload the remaining videos tomorrow.")
    if reason == "uploadLimitExceeded":
        return UploadLimitExceeded("The channel reached its daily upload limit.")
    if status == 401 or reason in ("authError", "insufficientPermissions"):
        return AuthFailed(f"Not authorized ({message}). Sign in to the channel again.")
    if reason == "invalidPublishAt":
        return UploadError("YouTube rejected the publish time: recompute the schedule.")
    if reason == "youtubeSignupRequired":
        return UploadError("This Google account has no YouTube channel.")
    return UploadError(f"{message} ({reason or status})")


def build_body(meta: Metadata, category_id: str, publish_at: str, made_for_kids: bool) -> dict:
    snippet = {"title": meta.title, "description": meta.description, "categoryId": category_id}
    if meta.tags:
        snippet["tags"] = meta.tags
    return {
        "snippet": snippet,
        "status": {
            # publishAt only works for private videos: YouTube makes them public at that time.
            "privacyStatus": "private",
            "publishAt": publish_at,
            "selfDeclaredMadeForKids": made_for_kids,
        },
    }


def upload_video(service, path: Path, body: dict,
                 on_progress: Callable[[float], None] | None = None,
                 should_cancel: Callable[[], bool] | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> str:
    """Uploads the file in chunks, retrying network errors and 5xx. Returns the YouTube video id."""
    media = MediaFileUpload(str(path), chunksize=config.UPLOAD_CHUNK_SIZE, resumable=True)
    try:
        request = service.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        attempt = 0
        while response is None:
            if should_cancel and should_cancel():
                raise Cancelled("Upload stopped.")
            error = None
            try:
                status, response = request.next_chunk()
                if status and on_progress:
                    on_progress(status.progress())
                attempt = 0
            except HttpError as e:
                if e.resp.status not in RETRIABLE_STATUS:
                    raise _classify(e) from e
                error = f"HTTP {e.resp.status}"
            except RefreshError as e:
                raise AuthFailed(f"Token expired or revoked ({e}).") from e
            except RETRIABLE_EXCEPTIONS as e:
                error = str(e) or type(e).__name__
            if error:
                attempt += 1
                if attempt > config.MAX_RETRIES:
                    raise UploadError(f"Failed after {config.MAX_RETRIES} retries: {error}")
                sleep(min(2 ** attempt, 60) + random.random())
        if "id" not in response:
            raise UploadError(f"Unexpected YouTube response: {response}")
        if on_progress:
            on_progress(1.0)
        return response["id"]
    finally:
        # MediaFileUpload keeps the file open, which would block moving it on Windows.
        fd = getattr(media, "_fd", None)
        if fd:
            fd.close()
