from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


@dataclass(frozen=True, slots=True)
class Track:
    artist: str
    title: str
    duration_seconds: int | None
    album: str | None = None
    source_url: str | None = None

    @property
    def identity(self) -> tuple[str, str]:
        return (self.artist.casefold().strip(), self.title.casefold().strip())


class ControlAction(StrEnum):
    STOP = "stop"
    SKIP = "skip"
    PAUSE = "pause"
    RESUME = "resume"


@dataclass(frozen=True, slots=True)
class TrackStarted:
    track: Track
    source_message_id: int


@dataclass(frozen=True, slots=True)
class PlaybackControl:
    action: ControlAction


MusicEvent = TrackStarted | PlaybackControl


@dataclass(slots=True)
class ListenerProgress:
    accumulated_seconds: float = 0.0
    active_since: float | None = None

    def set_active(self, active: bool, now: float) -> None:
        if active:
            if self.active_since is None:
                self.active_since = now
            return
        self.deactivate(now)

    def deactivate(self, now: float) -> None:
        if self.active_since is None:
            return
        self.accumulated_seconds += max(0.0, now - self.active_since)
        self.active_since = None

    def listened_seconds(self, now: float) -> float:
        active = 0.0 if self.active_since is None else max(0.0, now - self.active_since)
        return self.accumulated_seconds + active
