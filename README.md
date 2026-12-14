# Shorts Scheduler

**Desktop app (PySide6) that spreads a folder of short videos evenly and randomly across your own YouTube channels and schedules each upload with `publishAt` through the official YouTube Data API.**

![CI](https://github.com/JPalgo/youtube-shorts-scheduler/actions/workflows/ci.yml/badge.svg)
![License: MIT](https://img.shields.io/badge/license-MIT-4FD8EB)
![Python](https://img.shields.io/badge/python-3.11%2B-0B1220?logo=python&logoColor=4FD8EB)
![Qt](https://img.shields.io/badge/PySide6-Qt%20for%20Python-111C2E?logo=qt&logoColor=4FD8EB)
![uv](https://img.shields.io/badge/managed%20with-uv-E9A23B)

![Plan tab of the demo: 14 videos split across 4 fictional channels with publish times](docs/plan-tab.png)

*The demo mode shows fictional channels and placeholder files, so you can try everything without any Google credentials.*

## Overview

If you run several YouTube channels of your own (one per topic, language or brand), uploading a batch of Shorts by hand means picking a channel, typing a title and setting a publish time for every single video. Shorts Scheduler does that in three steps:

1. **Channels**: sign in to your channels with official Google OAuth and set publishing hours per channel.
2. **Videos**: point it at a local folder or paste Google Drive links, and set a title/description template.
3. **Plan and upload**: split the videos randomly and equally across the channels, compute publish times, and upload everything as scheduled. YouTube publishes the videos itself at the set times, so the computer does not have to stay on.

It only works with channels you own or manage, uses the official API and OAuth consent, and never stores your Google password.

## Features

- **Random, equal split**: videos are shuffled and dealt out like cards, so channel counts differ by at most one (15 videos on 5 channels is 3 each; 17 is 4, 4, 3, 3, 3, and the two channels that get the extra videos are chosen at random, not always the first ones) and no video lands on two channels.
- **Per-channel publishing hours**: each channel takes its own hours first. Extra videos get random free times of the same day between the first and the last hour (5 minute grid, at least 10 minutes apart); the next day starts only when the window is full. All times are stored in UTC, entered in a configurable time zone, and DST changes are handled (covered by a test).
- **Scheduled uploads**: private upload with `publishAt`, so YouTube makes the video public by itself. A time that has passed (or is too close) is refused instead of publishing the video immediately.
- **Resumable chunked upload** with retries for network errors and 5xx, correct handling of YouTube's `308 Resume Incomplete`, and clean cancellation.
- **Never uploads the same video twice**: every video is fingerprinted by the MD5 of its content, the same value Google Drive reports as `md5Checksum`. Renames, copies and a video that shows up on Drive after being uploaded from disk are all recognised.
- **Optional Google Drive ingest** (read-only scope): paste file and folder links in any layout, the app resolves them, downloads each video just before its upload, **verifies the MD5**, and deletes the local copy afterwards. Nothing on Drive is modified.
- **Parallel channels, sequential per channel**: several channels upload at once, a channel never uploads two videos at the same time. A daily upload limit (default 6, see below) is enforced under concurrency (in-flight uploads are reserved against it).
- **Dry run with a `FakeUploader`**: runs every check and the whole pipeline without credentials or network. The pipeline replaces the uploader itself in dry-run mode, so a dry run cannot send anything by accident.
- **Failure handling**: quota exhausted halts the run, a channel's own upload limit blocks only that channel, revoked tokens flag only that channel for re-login, and videos left "uploading" after a crash are flagged for a manual check instead of being retried blindly.
- Title/description templates (`{file}`, `{channel}`), per-video overrides, tags, category, `#Shorts` tag, duration/orientation warnings when `ffprobe` is installed.

## Architecture

The upload logic is plain Python and does not import Qt. The GUI wraps it in a thread and forwards its events as signals, which is what makes the pipeline testable with a fake uploader.

```mermaid
flowchart LR
    subgraph GUI["gui (PySide6)"]
        Tabs["Channels / Videos / Plan / History tabs"]
        Worker["UploadWorker (QThread)"]
    end
    subgraph Core["core (no Qt)"]
        Scanner["scanner<br/>MD5 fingerprint, dedupe"]
        Planning["planning<br/>distributor + scheduler"]
        Pipeline["UploadPipeline<br/>one queue per channel"]
        DB[("SQLite<br/>channels, videos, log")]
    end
    subgraph Backends["backends (interfaces)"]
        YT["YouTubeUploaderProvider<br/>resumable upload + publishAt"]
        Fake["FakeUploaderProvider<br/>dry run + tests"]
        Drive["DriveSource<br/>download + MD5 check"]
    end
    Tabs --> Scanner --> DB
    Tabs --> Planning --> DB
    Tabs --> Worker --> Pipeline
    Pipeline --> DB
    Pipeline -->|real run| YT
    Pipeline -->|dry run| Fake
    Pipeline --> Drive
    YT --> API["YouTube Data API v3"]
    Drive --> DAPI["Google Drive API (read-only)"]
```

Upload of one video:

```mermaid
sequenceDiagram
    participant P as UploadPipeline
    participant S as Drive source
    participant U as Uploader
    participant D as SQLite
    P->>D: reserve a slot of the daily limit
    opt video comes from Drive
        P->>S: download to cache
        S-->>P: file (MD5 verified)
    end
    P->>D: status = uploading
    P->>U: upload(file, body with publishAt)
    U-->>P: YouTube video id
    P->>D: status = scheduled (+ move file to published/)
    P->>P: delete cached copy
```

## Tech stack

Python 3.11+, PySide6 (Qt for Python), `google-api-python-client` + `google-auth-oauthlib` (YouTube Data API v3, Drive API v3), SQLite (`sqlite3`), `zoneinfo`, uv, pytest, ruff, GitHub Actions.

## Getting started

Requires [uv](https://docs.astral.sh/uv/) (it installs Python for you).

```bash
git clone https://github.com/JPalgo/youtube-shorts-scheduler.git
cd youtube-shorts-scheduler
uv sync

# 1. headless walk-through: split, plan, dry run, simulated upload (no credentials)
uv run shorts-scheduler demo

# 2. the desktop app with fictional channels (no credentials, nothing touches the network)
uv run shorts-scheduler gui --demo

# 3. the real app
uv run shorts-scheduler
```

### Using it with your own channels

1. In [Google Cloud Console](https://console.cloud.google.com/) create a project and enable **YouTube Data API v3** (and **Google Drive API** if you want the Drive ingest).
2. Configure the OAuth consent screen, add the scopes `youtube.upload`, `youtube.readonly` (and `drive.readonly` for Drive), and publish the app. In *Testing* mode, sign-ins expire after 7 days. A published app that requests the sensitive `youtube.upload` scope shows an "unverified app" warning on the consent screen until it goes through Google's OAuth verification; for your own channels you can continue past it (Advanced, then continue), and the app works the same either way.
3. Create an OAuth client of type **Desktop app** and download the JSON.
4. Start the app and select that file in the **Channels** tab (or **File > Select client_secret.json**). It is copied to the data directory (`~/.shorts-scheduler`, override with `SHORTS_SCHEDULER_HOME`) and is git-ignored. Never commit it.
5. Click **Add channel** and sign in; repeat for each of your channels.

Two things to know about YouTube itself: videos uploaded through an API project that has not passed YouTube's [API compliance audit](https://support.google.com/youtube/contact/yt_api_form) are locked to private, which also disables scheduled publishing; and the API quota belongs to the Google Cloud project, not to a channel, and is shared by all channels that use it. Uploads are expensive against that quota, so the number of uploads per day is limited by your project quota. The app's **Uploads per day** setting defaults to a conservative 6; check your quota in the Google Cloud console and raise it only if your project allows more.

Publishing hours are interpreted in the time zone given by `SHORTS_SCHEDULER_TZ` (an IANA name such as `Europe/Warsaw`; default `UTC`).

### Screenshots

`uv run python scripts/capture_screenshots.py docs` renders the demo window headlessly (`QT_QPA_PLATFORM=offscreen`) and regenerates the images in `docs/`. On Windows the offscreen platform needs a font directory, so set `QT_QPA_FONTDIR=C:/Windows/Fonts` first (PowerShell: `$env:QT_QPA_FONTDIR = "C:/Windows/Fonts"`).

The **Channels** tab, where each channel gets its publishing hours:

![Channels tab of the demo with per-channel publishing hours](docs/channels-tab.png)

## Testing

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
```

The tests need no credentials and no network. They cover the distributor, the scheduler (DST, buffer, gaps, window overflow), metadata validation, the scanner and database, the YouTube error classification and retries, a **real resumable upload over HTTP against a local mock server that answers `308`**, Drive link parsing/resolution/download with MD5 verification, the whole upload pipeline with the `FakeUploader` (parallelism, daily limit, stop, quota/auth/limit failures, dry run), the headless demo and a headless GUI smoke test.

Not covered: the live YouTube and Drive services themselves (that needs real credentials), so those calls are verified only up to the HTTP layer.

## Project structure

```
src/shorts_scheduler/
  config.py        paths, constants, categories
  models.py        dataclasses, status constants, default settings
  db.py            SQLite layer (thread-safe)
  distributor.py   random equal split
  scheduler.py     publishAt computation (slots, random fill-in, DST, safety check)
  planning.py      split + schedule + recompute used by GUI, CLI and tests
  metadata.py      title/description templates and validation
  scanner.py       folder/Drive sync, MD5 fingerprint, ffprobe warnings, move after upload
  drive.py         Drive links, listing, download with MD5 verification
  auth.py          OAuth (Desktop client), token storage and refresh
  youtube_api.py   resumable upload, error classification
  uploaders.py     Uploader / UploaderProvider / VideoSource interfaces + YouTube, Fake, Drive implementations
  pipeline.py      Qt-free upload pipeline (queues, limits, stop, failure handling)
  demo.py, cli.py  fictional data, `demo` / `gui` commands
  gui/             PySide6 tabs, theme, QThread wrapper
tests/             pytest suite
scripts/           screenshot generator
```

## Design decisions and trade-offs

- **Pipeline without Qt, uploaders behind an interface.** The expensive-to-test part (queues, limits, failures) runs against a `FakeUploaderProvider` that can inject latency and errors, so concurrency and failure handling are tested without a network. The cost is one extra layer between the GUI and the API.
- **A dry run cannot upload.** Instead of an `if dry_run` around the API call, the pipeline swaps the provider for the fake one in its constructor, whatever it was given.
- **Content fingerprint instead of file names.** MD5 matches Drive's `md5Checksum`, so one identity works for both sources. MD5 is used for identity and corruption detection only, not for security.
- **Uploads are not auto-retried after a crash.** A video stuck in `uploading` may or may not have reached YouTube, so it is flagged for a manual check. That trades convenience for never publishing a duplicate.
- **Random times are bounded by the channel's own window** (first to last hour, 5 minute grid, 10 minute gap) and are never widened, so the schedule stays predictable.
- **One lock around SQLite.** Simple and safe for a desktop app with a handful of threads; it would not scale to a server workload, which is not the goal here.
- **Everything stays local.** Tokens and the database live in the user's data directory; the app talks only to Google's APIs.

## What I'd improve next

- Persist the resumable-session URI so an interrupted upload can resume after an app restart.
- Add a type checker (pyright or mypy) to CI and test on Windows and macOS runners as well.
- Package it as a single installable app (PyInstaller or briefcase).
- Per-channel time zones and a calendar view of the plan.
- Richer GUI tests (table edits, per-video text editing).
- Localised UI strings.

## License

[MIT](LICENSE) © 2026 Jakub Pawlikowski
