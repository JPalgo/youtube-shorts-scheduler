from types import SimpleNamespace

from shorts_scheduler.metadata import Metadata, parse_tags, resolve, validate
from shorts_scheduler.models import DEFAULT_SETTINGS

VIDEO = SimpleNamespace(stem="cat_jump", title="Own title", description="Own description")


def settings(**kw):
    return {**DEFAULT_SETTINGS, **kw}


def test_shared_title_with_placeholders():
    m = resolve(VIDEO, settings(shared_title="{file} | {channel}", shared_desc="Text"), "My channel")
    assert m.title == "cat_jump | My channel"
    assert m.description == "Text\n\n#Shorts"


def test_unknown_channel_keeps_placeholder():
    m = resolve(VIDEO, settings(shared_title="{file} {channel}"))
    assert m.title == "cat_jump {channel}"


def test_per_video_mode():
    m = resolve(VIDEO, settings(title_mode="per_video", desc_mode="per_video"))
    assert m.title == "Own title"
    assert m.description.startswith("Own description")


def test_shorts_tag_not_duplicated_and_optional():
    m = resolve(VIDEO, settings(shared_desc="Fun #shorts"))
    assert m.description == "Fun #shorts"
    m = resolve(VIDEO, settings(shared_desc="Text", add_shorts_tag="0"))
    assert m.description == "Text"


def test_parse_tags():
    assert parse_tags(" cat, #animals ,, funny ") == ["cat", "animals", "funny"]


def test_validate():
    assert validate(Metadata("OK", "text", [])) == []
    assert "empty title" in validate(Metadata("", "", []))
    assert any("100" in p for p in validate(Metadata("x" * 101, "", [])))
    assert any("<" in p for p in validate(Metadata("a <b>", "", [])))
    assert any("bytes" in p for p in validate(Metadata("t", "ó" * 2600, [])))  # 2 bytes each
    assert any("tags" in p for p in validate(Metadata("t", "", ["x" * 600])))
