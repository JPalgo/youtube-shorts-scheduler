import threading

from shorts_scheduler import auth, config, youtube_api
from shorts_scheduler.models import (
    STATUS_FAILED,
    STATUS_PLANNED,
    STATUS_SCHEDULED,
)
from shorts_scheduler.pipeline import ACCOUNT_REAUTH, UploadPipeline
from shorts_scheduler.uploaders import FakeUploaderProvider

from .helpers import RecordingListener, make_db


def test_real_run_uploads_moves_file_and_counts_quota(tmp_path):
    db, folder, (v1, v2) = make_db(tmp_path, past_for={1})
    provider = FakeUploaderProvider()
    summary = UploadPipeline(db, provider).run()

    done = db.get_video(v1)
    assert (done.status, done.youtube_id) == (STATUS_SCHEDULED, "fake0001")
    assert not (folder / "v0.mp4").exists()
    assert (folder / config.PUBLISHED_SUBDIR / "Channel 0" / "v0.mp4").exists()
    body = provider.uploads[0].body
    assert body["status"]["publishAt"] == done.publish_at
    assert body["snippet"]["title"] == "v0"  # default shared title "{file}"
    assert db.quota_today() == 1
    assert (summary.done, summary.total) == (1, 2)
    # the video whose time is in the past is refused instead of being published immediately
    late = db.get_video(v2)
    assert late.status == STATUS_FAILED and "recompute" in late.error


def test_dry_run_changes_nothing_but_validates(tmp_path):
    db, folder, (v1, v2) = make_db(tmp_path, past_for={1})
    listener = RecordingListener()
    # a real provider is passed on purpose: a dry run must ignore it
    pipeline = UploadPipeline(db, provider=object(), dry_run=True, listener=listener)
    summary = pipeline.run()

    assert summary.dry_run and summary.done == 1
    assert db.get_video(v1).status == STATUS_PLANNED
    assert (folder / "v0.mp4").exists()
    assert db.quota_today() == 0
    assert len(pipeline.provider.uploads) == 1  # the fake uploader did see the request
    assert any("[DRY RUN]" in message for _, message in listener.logs)
    bad = db.get_video(v2)
    assert bad.status == STATUS_FAILED and "recompute" in bad.error


def test_invalid_metadata_fails_the_video_not_the_run(tmp_path):
    db, _, (v1, v2) = make_db(tmp_path)
    db.set_setting("shared_title", "x" * 150)
    provider = FakeUploaderProvider()
    UploadPipeline(db, provider).run()
    assert provider.uploads == []
    assert "title" in db.get_video(v1).error


def test_missing_file_fails_with_hint(tmp_path):
    db, folder, (v1, _) = make_db(tmp_path)
    (folder / "v0.mp4").unlink()
    UploadPipeline(db, FakeUploaderProvider()).run()
    assert "File not found" in db.get_video(v1).error


def test_daily_limit_stops_new_uploads(tmp_path):
    db, _, (v1, v2) = make_db(tmp_path)
    db.set_setting("daily_limit", "0")
    provider = FakeUploaderProvider()
    UploadPipeline(db, provider).run()
    assert provider.uploads == []
    assert db.get_video(v1).status == STATUS_PLANNED


def test_daily_limit_respected_under_parallelism(tmp_path):
    db, _, _ = make_db(tmp_path, channels=3, per_channel=2)
    db.set_setting("daily_limit", "2")
    provider = FakeUploaderProvider(delay=0.05)
    UploadPipeline(db, provider).run()
    statuses = [v.status for v in db.list_videos()]
    assert statuses.count(STATUS_SCHEDULED) == 2
    assert statuses.count(STATUS_PLANNED) == 4
    assert db.quota_today() == 2


def test_channels_upload_in_parallel_one_video_per_channel(tmp_path):
    db, _, _ = make_db(tmp_path, channels=3, per_channel=2)
    # all 3 channels must be uploading at the same time, otherwise the barrier times out
    provider = FakeUploaderProvider(barrier=threading.Barrier(3, timeout=30))
    UploadPipeline(db, provider).run()

    assert len(provider.uploads) == 6
    assert all(v.status == STATUS_SCHEDULED for v in db.list_videos())
    assert provider.max_concurrent == 3             # 3 channels at once
    assert provider.max_concurrent_per_account == 1  # never two videos of one channel at once


def test_parallel_one_is_sequential(tmp_path):
    db, _, _ = make_db(tmp_path, channels=3, per_channel=2)
    db.set_setting("parallel", "1")
    provider = FakeUploaderProvider(delay=0.02)
    UploadPipeline(db, provider).run()
    assert len(provider.uploads) == 6 and provider.max_concurrent == 1


def test_stop_halts_all_channels(tmp_path):
    db, _, _ = make_db(tmp_path, channels=3, per_channel=3)
    provider = FakeUploaderProvider(delay=0.2)
    pipeline = UploadPipeline(db, provider)
    threading.Timer(0.05, pipeline.request_stop).start()
    summary = pipeline.run()
    assert summary.stopped
    assert len(provider.uploads) == 0  # the running uploads are cancelled, nothing new starts
    assert sum(v.status == STATUS_PLANNED for v in db.list_videos()) == 9


def test_quota_exceeded_halts_everything_and_keeps_videos_planned(tmp_path):
    db, _, (v1, v2) = make_db(tmp_path)
    provider = FakeUploaderProvider(fail_with=[youtube_api.QuotaExceeded("quota")])
    UploadPipeline(db, provider).run()
    assert db.get_video(v1).status == STATUS_PLANNED
    assert db.get_video(v2).status == STATUS_PLANNED
    assert db.quota_today() == 0


def test_channel_upload_limit_blocks_only_that_channel(tmp_path):
    db, _, ids = make_db(tmp_path, channels=2, per_channel=2)
    provider = FakeUploaderProvider(fail_with=[youtube_api.UploadLimitExceeded("limit")])
    db.set_setting("parallel", "1")  # deterministic order: channel 0 runs first and hits its limit
    UploadPipeline(db, provider).run()
    channel0 = [db.get_video(v).status for v in ids[:2]]
    channel1 = [db.get_video(v).status for v in ids[2:]]
    assert channel0 == [STATUS_PLANNED, STATUS_PLANNED]
    assert channel1 == [STATUS_SCHEDULED, STATUS_SCHEDULED]


def test_auth_failure_flags_channel_for_reauth(tmp_path):
    db, _, (v1, v2) = make_db(tmp_path)
    provider = FakeUploaderProvider(fail_with=[youtube_api.AuthFailed("revoked")])
    UploadPipeline(db, provider).run()
    account = db.list_accounts()[0]
    assert account.needs_reauth
    assert db.get_video(v1).error == ACCOUNT_REAUTH
    assert db.get_video(v2).status == STATUS_PLANNED


def test_expired_token_when_opening_the_uploader(tmp_path):
    db, _, (v1, _) = make_db(tmp_path)
    account_id = db.list_accounts()[0].id
    provider = FakeUploaderProvider(unauthorized={account_id})
    UploadPipeline(db, provider).run()
    assert db.list_accounts()[0].needs_reauth
    assert db.get_video(v1).status == STATUS_PLANNED


def test_other_errors_fail_only_that_video(tmp_path):
    db, _, (v1, v2) = make_db(tmp_path)
    provider = FakeUploaderProvider(fail_with=[youtube_api.UploadError("boom")])
    UploadPipeline(db, provider).run()
    assert db.get_video(v1).status == STATUS_FAILED and db.get_video(v1).error == "boom"
    assert db.get_video(v2).status == STATUS_SCHEDULED


def test_disabled_channel_is_postponed(tmp_path):
    db, _, (v1, _) = make_db(tmp_path)
    db.set_account_enabled(db.list_accounts()[0].id, False)
    provider = FakeUploaderProvider()
    UploadPipeline(db, provider).run()
    assert provider.uploads == []
    assert db.get_video(v1).status == STATUS_PLANNED and "disabled" in db.get_video(v1).error


def test_fake_provider_reauth_error_type():
    provider = FakeUploaderProvider(unauthorized={1})
    account = type("A", (), {"id": 1})()
    try:
        provider.open(account)
    except auth.ReauthRequired:
        pass
    else:
        raise AssertionError("expected ReauthRequired")
