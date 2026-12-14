"""Official Google OAuth for the user's own channels. Tokens are stored per channel in the data directory.

The OAuth client (``client_secret.json``, type "Desktop app") is created by the user in Google Cloud and is
never part of this repository.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import google_auth_httplib2
from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import build_http

from . import config


class ReauthRequired(Exception):
    """The token expired or was revoked: the channel has to be signed in again."""


def has_client_secret() -> bool:
    return config.paths().client_secret_path.exists()


def install_client_secret(src: Path) -> None:
    """Copies client_secret.json into the data directory after checking that it is a Desktop-app client."""
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise ValueError(f"Cannot read the file: {e}") from e
    if "installed" not in data:
        kind = next(iter(data), "?")
        raise ValueError(
            f"This is not a \"Desktop app\" OAuth client (the file contains \"{kind}\"). "
            "Create credentials of type Desktop app in Google Cloud."
        )
    paths = config.paths()
    paths.ensure()
    if src.resolve() != paths.client_secret_path.resolve():
        shutil.copyfile(src, paths.client_secret_path)


def run_oauth_flow(scopes: list[str] | None = None, timeout: int = config.OAUTH_TIMEOUT) -> Credentials:
    """Opens the system browser, the user signs in and picks a channel. Blocks until done."""
    flow = InstalledAppFlow.from_client_secrets_file(str(config.paths().client_secret_path),
                                                     scopes or config.SCOPES)
    return flow.run_local_server(
        port=0,
        prompt="select_account consent",
        authorization_prompt_message="",
        success_message="Signed in. You can close this tab and return to Shorts Scheduler.",
        timeout_seconds=timeout,
    )


def token_path(channel_id: str) -> Path:
    return config.paths().tokens_dir / f"{channel_id}.json"


def save_credentials(creds: Credentials, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(creds.to_json(), encoding="utf-8")


def make_http(creds: Credentials) -> google_auth_httplib2.AuthorizedHttp:
    # Google's build_http() disables treating HTTP 308 as a redirect. YouTube and Drive answer 308
    # ("send the next chunk") during resumable uploads; a bare httplib2.Http() would fail with
    # "Redirected but the response is missing a Location".
    http = build_http()
    http.timeout = config.HTTP_TIMEOUT
    return google_auth_httplib2.AuthorizedHttp(creds, http=http)


def build_api(creds: Credentials, name: str, version: str):
    return build(name, version, http=make_http(creds), cache_discovery=False)


def load_credentials(token_file: str, scopes: list[str] | None = None) -> Credentials:
    path = Path(token_file)
    if not path.exists():
        raise ReauthRequired("No saved token.")
    creds = Credentials.from_authorized_user_file(str(path), scopes or config.SCOPES)
    if not creds.valid:
        if not creds.refresh_token:
            raise ReauthRequired("The token has no refresh_token.")
        try:
            creds.refresh(Request())
        except RefreshError as e:
            raise ReauthRequired(f"Token expired or revoked ({e}).") from e
        except TransportError as e:
            raise ConnectionError(f"Cannot reach Google: {e}") from e
        save_credentials(creds, path)
    return creds
