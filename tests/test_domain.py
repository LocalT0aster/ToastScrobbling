from discord_lastfm_scrobbler.domain import ListenerProgress


def test_listener_progress_accumulates_only_while_active() -> None:
    progress = ListenerProgress()
    progress.set_active(True, now=10.0)

    assert progress.listened_seconds(now=15.0) == 5.0

    progress.deactivate(now=18.0)
    assert progress.listened_seconds(now=30.0) == 8.0

    progress.set_active(True, now=40.0)
    assert progress.listened_seconds(now=42.5) == 10.5


def test_repeated_active_updates_do_not_reset_interval() -> None:
    progress = ListenerProgress()
    progress.set_active(True, now=10.0)
    progress.set_active(True, now=15.0)

    assert progress.listened_seconds(now=20.0) == 10.0
