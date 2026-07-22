# Discord Last.fm Scrobbler

A Discord bot that watches configured music bots such as Jockie Music and Minerea, tracks who is actually listening in their voice channel, scrobbles eligible plays to each linked user's Last.fm account, and provides moderator-controlled thread cleanup utilities.

## Counting rule

The threshold is deliberately **50% of the full track duration per user**:

- Listening time accumulates only while the user is in the same voice/stage channel as the music bot.
- Self-deafened and server-deafened time does not count.
- Leaving and rejoining the same track preserves already-heard time.
- Paused time does not count when the music bot emits a recognizable pause/resume message.
- A skip or stop before that user's halfway threshold does not count.
- Once that user reaches halfway, the scrobble is durably queued. Skipping afterward still counts.
- There is no Last.fm-style four-minute shortcut for long tracks; this project follows the requested halfway rule literally.

Discord does not expose a user's local output volume, so the bot cannot detect someone who locally muted Discord without using Discord's deafening control.

## Architecture

- `discord.py` receives music-bot messages and voice-state changes.
- `parsers.py` extracts track metadata and playback controls from Jockie-/Minerea-like messages and embeds.
- `PlaybackManager` maintains independent listening intervals for every human listener.
- SQLite stores linked accounts, a unique retryable scrobble outbox, and persistent weekly thread-cleanup schedules.
- Last.fm session keys are encrypted at rest with Fernet.
- Users receive the Last.fm authorization flow in a direct message; this bot never receives their Last.fm password.
- The DM confirmation button is persistent, so an outstanding setup can still be completed after a bot restart.

## Requirements

- A Discord application and bot token
- A Last.fm API key and shared secret
- For a native install: [`uv`](https://docs.astral.sh/uv/) and Python 3.14
- For a container install: Docker Engine with the Compose plugin; host Python and uv are not required

## 1. Create and configure the Discord bot

1. Create an application in the Discord Developer Portal and add a bot user.
2. Under **Bot → Privileged Gateway Intents**, enable **Message Content Intent**. Discord classifies message content, embeds, attachments, and components as message-content data, so the parser cannot work without it.
3. Invite the bot with the `bot` and `applications.commands` scopes.
4. Grant it at least **View Channels** and **Send Messages** where music bots post playback updates. For thread cleanup, also grant **Read Message History**, **Manage Messages**, **Send Messages in Threads**, and **Manage Threads** on the relevant parent channels.
5. Enable Discord Developer Mode, right-click every Jockie Music/Minerea bot instance you use, and choose **Copy User ID**. Jockie can have multiple instances with different IDs.

The Server Members privileged intent is not required. The bot caches voice-channel members through voice-state events. Users must allow direct messages from the server while linking Last.fm; the bot reports privately when Discord blocks the setup DM.

## 2. Create a Last.fm API account

Create an API account at Last.fm and copy its API key and shared secret. The account-link flow uses Last.fm's desktop-style token authorization and stores the resulting session key.

## 3. Configure the project

```bash
cp .env.example .env
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Put the generated value into `APP_ENCRYPTION_KEY`, then fill in:

```dotenv
DISCORD_TOKEN=...
LASTFM_API_KEY=...
LASTFM_API_SECRET=...
APP_ENCRYPTION_KEY=...
MUSIC_BOT_IDS=123456789012345678,987654321098765432
```

`MUSIC_TEXT_CHANNEL_IDS` is optional. Set it to a comma-separated allowlist when your music bots post unrelated messages in other channels.

During development, set `SYNC_GUILD_ID` to your test server's ID so slash-command changes appear immediately. Remove it for global command sync in production.

## 4. Install, test, and run with uv

```bash
uv sync --dev
uv run pytest
uv run discord-lastfm-scrobbler
```

`uv sync` creates the environment and generates/updates `uv.lock`. Commit the lockfile after resolving dependencies on a networked machine.

## 5. Run on a server with Docker Compose

The production image uses a build/runtime split:

- The builder is Chainguard's public Python development image. It contains `uv`, and dependency installation runs as UID `65532`, not root.
- `uv` creates a non-editable `/app/.venv`. A committed `uv.lock` is enforced with `uv sync --locked` when present.
- The final image is Chainguard's minimal Python runtime. It contains no shell, package manager, pip, uv, compiler, or project source tree outside the installed virtual environment.
- Compose runs the bot as UID/GID `65532`, drops every Linux capability, enables `no-new-privileges`, makes the root filesystem read-only, limits PIDs, and mounts only `/data` and a small temporary `/tmp`.
- No ports are published. Discord and Last.fm connections are outbound.

This build/run split is preferable to installing into a separate Alpine runtime: copying a virtual environment between different libc or Python builds can break compiled wheels. The builder and runtime here use the same Chainguard Python ABI.

### Prepare the server

Install Docker Engine and its Compose plugin, then clone or extract this project. From the project directory:

```bash
cp .env.example .env
```

Fill the application settings in `.env` exactly as for the native setup. Keep:

```dotenv
DATABASE_PATH=data/scrobbler.sqlite3
SCROBBLER_IMAGE=discord-lastfm-scrobbler:local
SCROBBLER_VERSION=0.5.0
SCROBBLER_DATA_VOLUME=discord-lastfm-scrobbler-data
```

Compose overrides `DATABASE_PATH` to `/data/scrobbler.sqlite3` inside the container. Do not place quotes around Discord IDs, tokens, or the Fernet key.

For reproducible public images, generate and commit the lockfile before building:

```bash
uv lock
uv lock --check
```

The Dockerfile can resolve dependencies when `uv.lock` is absent so a source archive remains buildable, but it prints a warning. Registry/CI builds should always include the lockfile.

### Build and start locally

```bash
docker compose build --pull
docker compose up -d
docker compose logs -f bot
```

Useful checks:

```bash
docker compose ps
docker compose logs --tail=200 bot
docker compose restart bot
```

Stop the service without deleting its database:

```bash
docker compose down
```

Do not add `-v` unless you intentionally want to delete the named SQLite volume.

### Publish a public multi-architecture image

Log in to your registry, create a Buildx builder if necessary, and replace `REGISTRY/OWNER`:

```bash
docker login ghcr.io

docker buildx create --use --name scrobbler-builder 2>/dev/null || \
  docker buildx use scrobbler-builder

docker buildx build \
  --pull \
  --platform linux/amd64,linux/arm64 \
  --provenance=true \
  --sbom=true \
  --build-arg VERSION=0.5.0 \
  --build-arg BUILD_DATE="$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --build-arg VCS_REF="$(git rev-parse --short HEAD 2>/dev/null || printf unknown)" \
  -t REGISTRY/OWNER/discord-lastfm-scrobbler:0.5.0 \
  -t REGISTRY/OWNER/discord-lastfm-scrobbler:latest \
  --push .
```

On the server, set the published image in `.env`:

```dotenv
SCROBBLER_IMAGE=ghcr.io/OWNER/discord-lastfm-scrobbler:0.5.0
```

Then deploy without building from source:

```bash
docker compose pull
docker compose up -d --no-build
docker compose logs -f bot
```

Pin a version tag rather than `latest` for predictable upgrades. To upgrade, change `SCROBBLER_IMAGE`, then repeat `pull` and `up -d --no-build`.

### Back up the SQLite volume

Stop the bot first so the database and WAL files are consistent:

```bash
docker compose stop bot
mkdir -p backups
docker run --rm \
  -v "${SCROBBLER_DATA_VOLUME:-discord-lastfm-scrobbler-data}:/data:ro" \
  -v "$PWD/backups:/backup" \
  alpine:3.23 \
  tar -C /data -czf /backup/scrobbler-"$(date -u +%Y%m%dT%H%M%SZ)".tar.gz .
docker compose start bot
```

Keep the backup together with the same `APP_ENCRYPTION_KEY`; the database alone cannot decrypt stored Last.fm session keys.

### Restore a backup

```bash
docker compose down
BACKUP=backups/scrobbler-YYYYMMDDTHHMMSSZ.tar.gz
docker run --rm \
  -v "${SCROBBLER_DATA_VOLUME:-discord-lastfm-scrobbler-data}:/data" \
  -v "$PWD:/restore:ro" \
  alpine:3.23 \
  sh -c 'rm -rf /data/* /data/.[!.]* /data/..?* 2>/dev/null || true; tar -C /data -xzf "/restore/'"$BACKUP"'"; chown -R 65532:65532 /data'
docker compose up -d
```

## 6. Link a Last.fm account in DMs

Each listener runs `/lastfm setup` in a server where the bot is installed. The bot replies privately in the server and sends the actual setup to that user's direct messages:

1. Open the **Authorize the Discord scrobbler on Last.fm** link in the DM.
2. Grant access on Last.fm. The Discord bot never receives the user's password.
3. Return to the DM and press **Check authorization**.

The confirmation button is registered as a persistent Discord view, so it continues working after a bot restart as long as the Last.fm token has not expired. If a user blocks server DMs, the pending token is discarded and the bot asks them to enable DMs before retrying.

Other commands:

- `/lastfm link` is a compatibility alias for `/lastfm setup`.
- `/lastfm confirm` is a fallback when the DM button cannot be used.
- `/lastfm status` shows the linked account.
- `/lastfm unlink` removes the account and any pending setup.

Accounts are global to the Discord user, not tied to one server. Completing a new setup replaces the previously linked Last.fm account for that Discord user.

## 7. Thread cleanup utilities

Run these slash commands inside the thread being managed. They require **Manage Messages**; weekly scheduling also requires **Manage Threads**.

- `/thread wipe` deletes every message except the thread's first message. If weekly cleanup is active, its marker is preserved too.
- `/thread weekly-enable` immediately wipes the thread to its first message, posts the cleanup marker as the second message, and schedules cleanup every seven days.
- `/thread weekly-status` shows whether the schedule is active and its next run.
- `/thread weekly-disable` removes the schedule and marker.

Weekly schedules are stored in SQLite and survive bot restarts. At each run, the first message and marker are kept. If the marker was manually deleted, the next run clears the thread to its first message and recreates the marker. Archived threads are temporarily unarchived for cleanup and restored afterward.

`THREAD_CLEANUP_CHECK_SECONDS` controls how often the worker checks for due schedules; it defaults to five minutes. It does not change the seven-day cleanup interval.

## Music-bot parsing

Discord music bots do not provide a standard inter-bot playback event. This implementation therefore parses their public messages and embeds using several patterns:

- `Now Playing` / `Currently Playing` headings
- labeled `Song`, `Track`, `Artist`, `Album`, and `Duration` fields
- Markdown-linked track titles
- `Artist — Title` / `Artist - Title`
- progress text such as `00:42 / 03:33`
- common pause, resume, skip, stop, disconnect, and queue-ended messages

Jockie Music or Minerea can change their embed format without notice. When a configured message is not recognized, set:

```dotenv
DEBUG_MUSIC_MESSAGES=true
```

The bot will log a JSON snapshot of configured music-bot messages. Add the new format as a fixture in `tests/test_parser.py`, then adjust `src/discord_lastfm_scrobbler/parsers.py`. Restrict `MUSIC_TEXT_CHANNEL_IDS` first so diagnostics do not become noisy.

## Duration fallback

The embed's duration is preferred. If it is absent, the bot asks Last.fm `track.getInfo` for a duration. If neither source provides a positive duration, the track is not scrobbled because the halfway condition cannot be verified safely. Live streams are therefore intentionally unsupported.

## Persistence and failure behavior

- Linked accounts, eligible scrobbles, and weekly thread-cleanup schedules survive restarts.
- Temporary Last.fm failures use exponential backoff.
- Duplicate queue entries are prevented with a per-playback/per-user unique key.
- Invalid or revoked Last.fm sessions are marked failed; the user must run `/lastfm setup` again.
- Active playback state is not reconstructed after a bot restart. Tracking resumes on the next recognized now-playing message.

Protect `.env`, the SQLite database, and `APP_ENCRYPTION_KEY`. Encryption at rest protects the database file by itself, but anyone with both the key and database can recover Last.fm session keys.

## Observability

The bot logs to stderr with `%(asctime)s %(levelname)s %(name)s: %(message)s`. Set `LOG_LEVEL` (`DEBUG`, `INFO`, `WARNING`, …) to control verbosity; an unknown value falls back to `INFO` with a warning.

Decision points that used to fail silently now surface in the logs:

- A parser miss on an **embedded** music-bot message is a `WARNING` (possible format drift); the full payload is dumped at `INFO` only when `DEBUG_MUSIC_MESSAGES=true`.
- A track that starts while the music bot is not in a voice channel is a `WARNING` (no listeners will be tracked).
- A missing track duration is a `WARNING` that reports the parser value and points at `SOCKS_PROXY_URL` when Last.fm may be unreachable.
- Last.fm `track.getInfo` failures are `WARNING`s carrying the error and whether it is retryable.
- Scrobble enqueue, success, retry, permanent failure, and drop (unlinked user) are each logged.

Every `PIPELINE_SUMMARY_SECONDS` (default `300`, `0` disables) the bot logs a one-line health snapshot: active tracks, listeners, scrobbles queued this session, and the scrobble-queue status counts (`pending`, `processing`, `retry`, `completed`, `dead`).

## Local testing through a SOCKS proxy

If Discord or Last.fm is not directly reachable from your machine, route both outbound paths (Discord gateway/REST and the Last.fm API) through a SOCKS proxy:

```dotenv
SOCKS_PROXY_URL=socks5://127.0.0.1:1080
```

`socks4`, `socks5`, and `socks5h` (remote DNS) are supported; credentials may be passed as `socks5h://user:pass@host:port` and are redacted in logs. Leave `SOCKS_PROXY_URL` empty in production.

## Project layout

```text
src/discord_lastfm_scrobbler/
├── account_link.py # Last.fm setup and confirmation service
├── bot.py          # Discord events and application lifecycle
├── commands.py     # /lastfm DM setup and account commands
├── config.py       # environment configuration
├── crypto.py       # session-key encryption
├── db.py           # SQLite accounts and durable outbox
├── domain.py       # track/control/listener models
├── lastfm.py       # signed Last.fm API client
├── net.py          # SOCKS proxy connector factory
├── parsers.py      # Jockie/Minerea-style message parsing
├── playback.py        # per-user halfway tracking
├── thread_cleanup.py  # manual and scheduled thread wiping
├── thread_commands.py # /thread utility commands
└── worker.py          # retrying scrobble submission
```
