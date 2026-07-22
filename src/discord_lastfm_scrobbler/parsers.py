from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    pass

from .domain import ControlAction, MusicEvent, PlaybackControl, Track, TrackStarted

_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)]\((https?://[^)]+)\)")
_TIME_RE = re.compile(r"(?<!\d)(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?!\d)")
_PROGRESS_RE = re.compile(
    r"(?<!\d)(?:(?:\d{1,2}:)?\d{1,2}:\d{2})\s*(?:/|of|—|-|•|┃|\|)\s*"
    r"((?:\d{1,2}:)?\d{1,2}:\d{2})(?!\d)",
    re.IGNORECASE,
)
_NOW_PLAYING_RE = re.compile(r"\b(now|currently|started)\s+playing\b", re.IGNORECASE)
_BY_RE = re.compile(r"(?:^|\s)(?:by|artist\s*:)\s+(.+)$", re.IGNORECASE)
_LINK_BY_RE = re.compile(r"\s+by\s+", re.IGNORECASE)
_SEPARATOR_RE = re.compile(r"\s+(?:—|–|-|•|·|\|)\s+")  # noqa: RUF001

_CONTROL_PATTERNS: tuple[tuple[ControlAction, re.Pattern[str]], ...] = (
    (
        ControlAction.PAUSE,
        re.compile(r"^[^\w]*(?:playback\s+)?paused(?:\b|$)", re.IGNORECASE),
    ),
    (
        ControlAction.RESUME,
        re.compile(r"^[^\w]*(?:playback\s+)?resumed(?:\b|$)", re.IGNORECASE),
    ),
    (
        ControlAction.SKIP,
        re.compile(r"^[^\w]*(?:track\s+|song\s+)?skipped(?:\b|$)", re.IGNORECASE),
    ),
    (
        ControlAction.STOP,
        re.compile(
            r"^[^\w]*(?:(?:playback|player|music)\s+(?:has\s+been\s+)?)?"
            r"(?:stopped|disconnected|queue\s+(?:ended|is\s+empty)|"
            r"no\s+more\s+songs.*queue|nothing.*queue|left.*voice)(?:\b|$)",
            re.IGNORECASE,
        ),
    ),
)

_GENERIC_LABELS = {
    "now playing",
    "currently playing",
    "playing",
    "track",
    "song",
    "music",
}
_METADATA_PREFIXES = (
    "requested by",
    "requester",
    "duration",
    "volume",
    "queue",
    "loop",
    "source",
    "channel",
    "next up",
)


@dataclass(frozen=True, slots=True)
class EmbedSnapshot:
    title: str = ""
    description: str = ""
    author: str = ""
    footer: str = ""
    url: str | None = None
    fields: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class MessageSnapshot:
    message_id: int
    content: str = ""
    embeds: tuple[EmbedSnapshot, ...] = ()

    @classmethod
    def from_discord(cls, message: Any) -> MessageSnapshot:
        embeds = tuple(
            EmbedSnapshot(
                title=embed.title or "",
                description=embed.description or "",
                author=embed.author.name or "",
                footer=embed.footer.text or "",
                url=embed.url,
                fields=tuple((field.name, field.value) for field in embed.fields),
            )
            for embed in message.embeds
        )
        return cls(message_id=message.id, content=message.content or "", embeds=embeds)


class MusicMessageParser:
    """Heuristic parser for Jockie Music, Minerea, and similarly formatted embeds.

    Music bots do not expose a stable inter-bot playback API. Keeping the parser isolated makes
    format changes straightforward to test and patch.
    """

    def parse(self, snapshot: MessageSnapshot) -> MusicEvent | None:
        blocks = list(self._all_text_blocks(snapshot))
        if not blocks:
            return None

        explicit_control = self._extract_control(self._control_headers(snapshot))
        if explicit_control is not None:
            return PlaybackControl(explicit_control)

        if self._looks_like_track_start(snapshot, blocks):
            track = self._extract_track(snapshot)
            if track is not None:
                return TrackStarted(track=track, source_message_id=snapshot.message_id)

        control = self._extract_control(blocks)
        return PlaybackControl(control) if control is not None else None

    def _looks_like_track_start(self, snapshot: MessageSnapshot, blocks: list[str]) -> bool:
        if any(_NOW_PLAYING_RE.search(block) for block in blocks):
            return True

        for embed in snapshot.embeds:
            field_names = {self._normalize_label(name) for name, _ in embed.fields}
            has_track_field = bool(field_names & {"track", "song", "title"})
            has_artist_field = bool(field_names & {"artist", "author", "uploader"})
            if has_track_field and has_artist_field:
                return True

        joined = "\n".join(blocks)
        return _PROGRESS_RE.search(joined) is not None and bool(_MARKDOWN_LINK_RE.search(joined))

    def _extract_control(self, blocks: Iterable[str]) -> ControlAction | None:
        for block in blocks:
            normalized = self._clean_text(block).strip()
            for action, pattern in _CONTROL_PATTERNS:
                if pattern.search(normalized):
                    return action
        return None

    def _extract_track(self, snapshot: MessageSnapshot) -> Track | None:
        for embed in snapshot.embeds:
            track = self._extract_track_from_embed(embed)
            if track is not None:
                return track
        return self._extract_track_from_content(snapshot.content)

    def _extract_track_from_embed(self, embed: EmbedSnapshot) -> Track | None:
        fields = {
            self._normalize_label(name): self._clean_text(value) for name, value in embed.fields
        }
        title = self._first_field(fields, "title", "track", "song", "current track")
        artist = self._first_field(fields, "artist", "author", "uploader")
        album = self._first_field(fields, "album")
        source_url = embed.url

        description = embed.description or ""
        links = _MARKDOWN_LINK_RE.findall(description)
        if title is None and links:
            link_text = self._clean_text(links[0][0])
            source_url = links[0][1]
            # Jockie-style links embed both facts as "Title by Artist".
            by_parts = _LINK_BY_RE.split(link_text, maxsplit=1)
            if len(by_parts) == 2:
                title = by_parts[0].strip() or link_text
                artist = artist or by_parts[1].strip()
            else:
                title = link_text

        lines = self._candidate_lines(description)
        if title is None and embed.title and not self._is_generic(embed.title):
            title = self._clean_text(embed.title)
        if artist is None:
            artist = self._artist_from_lines(lines)

        if title is None:
            title = self._title_from_lines(lines)

        title, artist = self._split_combined_title_artist(title, artist, lines)

        if artist is None and embed.author and not self._is_generic(embed.author):
            artist = self._clean_text(embed.author)
        if artist is None and len(lines) >= 2 and title is not None:
            for line in lines:
                if line.casefold() != title.casefold():
                    artist = line
                    break

        duration = self._extract_duration(
            "\n".join(
                [
                    embed.title,
                    embed.description,
                    embed.author,
                    embed.footer,
                    *(value for _, value in embed.fields),
                ]
            ),
            fields,
        )

        title = self._clean_entity(title)
        artist = self._clean_entity(artist)
        album = self._clean_entity(album)
        if not title or not artist:
            return None
        return Track(
            artist=artist,
            title=title,
            duration_seconds=duration,
            album=album,
            source_url=source_url,
        )

    def _extract_track_from_content(self, content: str) -> Track | None:
        cleaned = self._clean_text(content)
        if not _NOW_PLAYING_RE.search(cleaned):
            return None
        cleaned = _NOW_PLAYING_RE.sub("", cleaned).lstrip(": -—")
        parts = _SEPARATOR_RE.split(cleaned, maxsplit=1)
        if len(parts) != 2:
            return None
        artist, title = (self._clean_entity(part) for part in parts)
        if not artist or not title:
            return None
        return Track(
            artist=artist,
            title=title,
            duration_seconds=self._extract_duration(content, {}),
        )

    def _split_combined_title_artist(
        self, title: str | None, artist: str | None, lines: list[str]
    ) -> tuple[str | None, str | None]:
        if title and artist:
            return title, artist

        candidates = [candidate for candidate in [title, *lines] if candidate]
        for candidate in candidates:
            parts = _SEPARATOR_RE.split(candidate, maxsplit=1)
            if len(parts) != 2:
                continue
            left, right = (self._clean_text(part) for part in parts)
            if title and not artist:
                title_folded = title.casefold()
                if left.casefold() == title_folded:
                    return title, right
                if right.casefold() == title_folded:
                    return title, left
                if candidate == title:
                    return right, left
            if not title and not artist:
                # Music-bot convention is usually "Artist - Title".
                return right, left
        return title, artist

    def _artist_from_lines(self, lines: list[str]) -> str | None:
        for line in lines:
            match = _BY_RE.search(line)
            if match:
                return self._clean_text(match.group(1))
        return None

    def _title_from_lines(self, lines: list[str]) -> str | None:
        for line in lines:
            if _BY_RE.search(line) or self._is_metadata_line(line) or self._is_generic(line):
                continue
            return line
        return None

    def _candidate_lines(self, text: str) -> list[str]:
        lines: list[str] = []
        for raw_line in text.splitlines():
            line = self._clean_text(raw_line).strip(" •┃|—-")
            if not line or self._is_metadata_line(line):
                continue
            if _TIME_RE.fullmatch(line):
                continue
            lines.append(line)
        return lines

    def _extract_duration(self, text: str, fields: dict[str, str]) -> int | None:
        for label in ("duration", "length", "time"):
            value = fields.get(label)
            if value:
                parsed = self._last_timestamp(value)
                if parsed is not None:
                    return parsed

        progress_match = _PROGRESS_RE.search(text)
        if progress_match:
            return self._parse_timestamp(progress_match.group(1))

        timestamps = list(_TIME_RE.finditer(text))
        if len(timestamps) >= 2:
            return self._parse_match(timestamps[-1])
        return None

    def _last_timestamp(self, text: str) -> int | None:
        matches = list(_TIME_RE.finditer(text))
        return self._parse_match(matches[-1]) if matches else None

    @staticmethod
    def _parse_timestamp(value: str) -> int:
        match = _TIME_RE.fullmatch(value.strip())
        if match is None:
            raise ValueError(f"Invalid timestamp: {value}")
        return MusicMessageParser._parse_match(match)

    @staticmethod
    def _parse_match(match: re.Match[str]) -> int:
        hours = int(match.group(1) or 0)
        minutes = int(match.group(2))
        seconds = int(match.group(3))
        return hours * 3600 + minutes * 60 + seconds

    @staticmethod
    def _first_field(fields: dict[str, str], *labels: str) -> str | None:
        for label in labels:
            value = fields.get(label)
            if value:
                return value
        return None

    @staticmethod
    def _control_headers(snapshot: MessageSnapshot) -> Iterable[str]:
        if snapshot.content:
            yield snapshot.content
        for embed in snapshot.embeds:
            if embed.title:
                yield embed.title
            if embed.author:
                yield embed.author

    @staticmethod
    def _all_text_blocks(snapshot: MessageSnapshot) -> Iterable[str]:
        if snapshot.content:
            yield snapshot.content
        for embed in snapshot.embeds:
            yield embed.title
            yield embed.author
            yield embed.description
            yield embed.footer
            for name, value in embed.fields:
                yield name
                yield value

    @staticmethod
    def _normalize_label(value: str) -> str:
        return MusicMessageParser._clean_text(value).casefold().strip(" :")

    @staticmethod
    def _clean_text(value: str) -> str:
        value = _MARKDOWN_LINK_RE.sub(lambda match: match.group(1), value)
        # Unescape markdown escapes (e.g. \_ in "Defragmented\_Soul") before
        # stripping emphasis; underscores are kept because they are common
        # literal characters in artist and track names.
        value = re.sub(r"\\(.)", r"\1", value)
        value = re.sub(r"[*~`]", "", value)
        value = re.sub(r"<a?:[^:>]+:\d+>", "", value)
        value = re.sub(r"\s+", " ", value)
        return value.strip()

    @classmethod
    def _clean_entity(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = cls._clean_text(value).strip("'\"“”‘’ •┃|—-")  # noqa: RUF001
        value = _TIME_RE.sub("", value)
        value = re.sub(r"\s+", " ", value).strip(" •┃|—-")
        return value or None

    @classmethod
    def _is_generic(cls, value: str) -> bool:
        normalized = cls._clean_text(value).casefold().strip(" :")
        return normalized in _GENERIC_LABELS or _NOW_PLAYING_RE.fullmatch(normalized) is not None

    @classmethod
    def _is_metadata_line(cls, line: str) -> bool:
        normalized = cls._clean_text(line).casefold().strip(" :")
        if any(normalized.startswith(prefix) for prefix in _METADATA_PREFIXES):
            return True
        return _PROGRESS_RE.search(normalized) is not None
