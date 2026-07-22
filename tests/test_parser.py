from discord_lastfm_scrobbler.domain import ControlAction, PlaybackControl, TrackStarted
from discord_lastfm_scrobbler.parsers import EmbedSnapshot, MessageSnapshot, MusicMessageParser


def test_parses_jockie_style_now_playing_embed() -> None:
    snapshot = MessageSnapshot(
        message_id=10,
        embeds=(
            EmbedSnapshot(
                title="Now Playing",
                description=(
                    "**[Never Gonna Give You Up](https://youtu.be/dQw4w9WgXcQ)**\n"
                    "by **Rick Astley**"
                ),
                footer="00:42 / 03:33 • Requested by someone",
            ),
        ),
    )

    event = MusicMessageParser().parse(snapshot)

    assert isinstance(event, TrackStarted)
    assert event.track.artist == "Rick Astley"
    assert event.track.title == "Never Gonna Give You Up"
    assert event.track.duration_seconds == 213
    assert event.track.source_url == "https://youtu.be/dQw4w9WgXcQ"


def test_parses_minerea_style_artist_dash_title() -> None:
    snapshot = MessageSnapshot(
        message_id=11,
        embeds=(
            EmbedSnapshot(
                author="Currently playing",
                title="Rick Astley — Never Gonna Give You Up",
                description="`00:00 / 03:33`",
            ),
        ),
    )

    event = MusicMessageParser().parse(snapshot)

    assert isinstance(event, TrackStarted)
    assert event.track.artist == "Rick Astley"
    assert event.track.title == "Never Gonna Give You Up"
    assert event.track.duration_seconds == 213


def test_parses_labeled_fields() -> None:
    snapshot = MessageSnapshot(
        message_id=12,
        embeds=(
            EmbedSnapshot(
                title="Now playing",
                fields=(
                    ("Song", "Teardrop"),
                    ("Artist", "Massive Attack"),
                    ("Album", "Mezzanine"),
                    ("Duration", "5:31"),
                ),
            ),
        ),
    )

    event = MusicMessageParser().parse(snapshot)

    assert isinstance(event, TrackStarted)
    assert event.track.artist == "Massive Attack"
    assert event.track.title == "Teardrop"
    assert event.track.album == "Mezzanine"
    assert event.track.duration_seconds == 331


def test_parses_jockie_started_playing_link() -> None:
    snapshot = MessageSnapshot(
        message_id=20,
        embeds=(
            EmbedSnapshot(
                description=(
                    "<:spotify:837244414308122684> \u200b Started playing "
                    "[**badness canwork** **by** **Defragmented\\_Soul**]"
                    "(https://open.spotify.com/track/40qW6CAuRD5DBFJQJGuq53)"
                ),
            ),
        ),
    )

    event = MusicMessageParser().parse(snapshot)

    assert isinstance(event, TrackStarted)
    assert event.track.artist == "Defragmented_Soul"
    assert event.track.title == "badness canwork"
    assert event.track.source_url == "https://open.spotify.com/track/40qW6CAuRD5DBFJQJGuq53"
    assert event.track.duration_seconds is None


def test_parses_skip_control_message() -> None:
    event = MusicMessageParser().parse(
        MessageSnapshot(message_id=13, content="Skipped the current track")
    )

    assert isinstance(event, PlaybackControl)
    assert event.action is ControlAction.SKIP


def test_ignores_unrelated_message() -> None:
    event = MusicMessageParser().parse(
        MessageSnapshot(message_id=14, content="Added 3 songs to the queue")
    )

    assert event is None


def test_parses_emoji_prefixed_pause() -> None:
    event = MusicMessageParser().parse(
        MessageSnapshot(message_id=15, embeds=(EmbedSnapshot(title="⏸ Paused"),))
    )

    assert isinstance(event, PlaybackControl)
    assert event.action is ControlAction.PAUSE
