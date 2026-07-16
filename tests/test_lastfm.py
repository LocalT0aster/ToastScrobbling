from discord_lastfm_scrobbler.lastfm import LastFmClient


def test_lastfm_signature_matches_documented_algorithm() -> None:
    client = LastFmClient(api_key="xxxxxxxx", api_secret="mysecret")

    signature = client.build_signature(
        {
            "api_key": "xxxxxxxx",
            "method": "auth.getSession",
            "token": "xxxxxxx",
        }
    )

    assert signature == "68afb32bee072407a63b6c41f3e1e2b4"
