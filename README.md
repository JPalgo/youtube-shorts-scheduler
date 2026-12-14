# Shorts Scheduler

![CI](https://github.com/JPalgo/youtube-shorts-scheduler/actions/workflows/ci.yml/badge.svg)

Small PySide6 desktop app for uploading a batch of Shorts to several of my own YouTube channels. It splits the videos randomly and evenly between the channels, gives each one a publish time and uploads it as private with `publishAt` through the official YouTube Data API, so YouTube publishes it later by itself.

It only works with channels you own or manage, goes through the official API and OAuth consent, and never stores your Google password.

![Plan tab in demo mode](docs/plan-tab.png)

(Demo mode, fictional channels and placeholder files.)

## Run

Needs [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run shorts-scheduler demo        # headless walk-through, no credentials
uv run shorts-scheduler gui --demo  # the GUI with fictional channels, no network
uv run shorts-scheduler             # the real app
```

## Setup with real channels

1. Create a Google Cloud project, enable YouTube Data API v3 (and Google Drive API if you want to load videos from Drive).
2. Set up the OAuth consent screen with the scopes `youtube.upload`, `youtube.readonly` (+ `drive.readonly`) and publish it. In Testing mode the sign-in expires after 7 days. Until the app is verified Google shows an "unverified app" warning; for your own channels you can click through it.
3. Create an OAuth client of type Desktop app and download the JSON.
4. Select that file in the Channels tab. It gets copied to `~/.shorts-scheduler` (override with `SHORTS_SCHEDULER_HOME`), which is git-ignored.
5. Add channel, sign in, repeat for each channel.

Publishing hours are read in the time zone from `SHORTS_SCHEDULER_TZ` (IANA name, e.g. `Europe/Warsaw`, default `UTC`).

Two YouTube things to know: an API project that has not passed YouTube's [API compliance audit](https://support.google.com/youtube/contact/yt_api_form) can only upload private videos (so no scheduled publishing), and the quota belongs to the Cloud project, shared by all channels. Uploads are expensive, so "Uploads per day" defaults to 6.

## How it works

- Videos are shuffled and dealt out like cards, so channel counts differ by at most one (17 videos on 5 channels = 4, 4, 3, 3, 3, and the channels that get the extra ones are random).
- Each channel has its own publishing hours. Videos fill those first; extra ones get random free times between the first and last hour of the same day (5 min grid, at least 10 min apart). Times are stored in UTC, DST is handled. A time that is already past or too close is refused instead of publishing right away.
- Upload is resumable and chunked, retries network errors and 5xx, and handles YouTube's `308 Resume Incomplete`.
- Every video is identified by the MD5 of its content (same as Drive's `md5Checksum`), so renamed or copied files and a file that later shows up on Drive are not uploaded twice.
- Drive links (files or folders) are read-only: each video is downloaded right before its upload, the MD5 is checked, and the local copy is deleted afterwards.
- Several channels upload in parallel, but one channel uploads one video at a time.
- Dry run swaps the real uploader for a `FakeUploader` in the pipeline constructor, so it can't send anything by accident.
- Quota exhausted stops the whole run, a revoked token only flags that channel. Videos left in "uploading" after a crash are flagged for a manual check, not retried (they may already be on YouTube).

The upload pipeline (`pipeline.py`) doesn't import Qt; the GUI runs it in a `QThread`. That's what lets the tests drive it with the fake uploader.

## Tests

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
```

No credentials or network needed. There's a test that does a real resumable upload over HTTP against a local mock server returning `308`, plus tests for the split, the scheduler (DST, gaps, window overflow), Drive link parsing and MD5 checks, the pipeline with the fake uploader, and a headless GUI smoke test. The live YouTube/Drive services are only tested up to the HTTP layer.

## Structure

- `src/shorts_scheduler/` - core logic: `distributor.py` (split), `scheduler.py` (publish times), `pipeline.py`, `youtube_api.py`, `drive.py`, `auth.py`, `db.py` (SQLite)
- `src/shorts_scheduler/gui/` - PySide6 tabs and theme
- `tests/` - pytest
- `scripts/capture_screenshots.py` - regenerates the images in `docs/` (on Windows set `QT_QPA_FONTDIR=C:/Windows/Fonts` first)

![Channels tab with per-channel publishing hours](docs/channels-tab.png)

## TODO

- save the resumable session URI so an upload can continue after restarting the app
- per-channel time zones
- package it with PyInstaller
- more GUI tests

## License

MIT
