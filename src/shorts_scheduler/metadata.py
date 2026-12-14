"""Title, description and tags of a video from the settings (shared / per video) plus validation."""

from __future__ import annotations

from dataclasses import dataclass

from . import config


@dataclass
class Metadata:
    title: str
    description: str
    tags: list[str]


def _fill(template: str, stem: str, channel: str | None) -> str:
    text = template.replace("{file}", stem)
    # Without a known channel (e.g. a preview before the split) the placeholder stays visible.
    return text if channel is None else text.replace("{channel}", channel)


def parse_tags(raw: str) -> list[str]:
    return [t.strip().lstrip("#") for t in raw.split(",") if t.strip().lstrip("#")]


def resolve(video, settings: dict[str, str], channel_title: str | None = None) -> Metadata:
    title = video.title if settings.get("title_mode") == "per_video" else settings.get("shared_title", "")
    description = video.description if settings.get("desc_mode") == "per_video" else settings.get("shared_desc", "")

    title = _fill(title, video.stem, channel_title).strip()
    description = _fill(description, video.stem, channel_title).strip()

    if settings.get("add_shorts_tag") == "1" and "#shorts" not in (title + " " + description).lower():
        description = (description + "\n\n#Shorts").strip()

    return Metadata(title=title, description=description, tags=parse_tags(settings.get("tags", "")))


def validate(meta: Metadata) -> list[str]:
    """Problems that YouTube would reject. An empty list means OK."""
    problems = []
    if not meta.title:
        problems.append("empty title")
    if len(meta.title) > config.MAX_TITLE_LEN:
        problems.append(f"title has {len(meta.title)} characters (max {config.MAX_TITLE_LEN})")
    if len(meta.description.encode("utf-8")) > config.MAX_DESC_BYTES:
        problems.append(f"description is too long (max {config.MAX_DESC_BYTES} bytes)")
    if any(c in meta.title + meta.description for c in "<>"):
        problems.append("title/description contains < or >, which YouTube rejects")
    if len(",".join(meta.tags)) > config.MAX_TAGS_LEN:
        problems.append(f"tags are too long (max {config.MAX_TAGS_LEN} characters in total)")
    return problems
