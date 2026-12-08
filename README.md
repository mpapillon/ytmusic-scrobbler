# YouTube Music Last.fm Scrobbler

The YouTube Music Last.fm Scrobbler is a Python application that fetches your YouTube Music listening history from the last 24 hours and scrobbles it to Last.fm.

## 🚀 Quick Start

### Prerequisites

1. Install Python 3.8+ and dependencies:
   ```bash
   # using pip (a venv is recommended)
   pip install -r requirements.txt
   ```

2. Get your Last.fm API credentials from [Last.fm API](https://www.last.fm/api/account/create)

3. Create a `.env` file:
   ```bash
   LAST_FM_API=your_lastfm_api_key
   LAST_FM_API_SECRET=your_lastfm_api_secret
   ```

### Authenticate

Before the first run, authenticate both services once:

1. **YouTube Music**, with the interactive login flow (see below for the headers to paste):
   ```bash
   python -m ytscrobbler auth ytmusic
   ```
2. **Last.fm**:
   ```bash
   python -m ytscrobbler auth lastfm
   ```
   The command prints an authorization URL. Open it, approve access, and the
   command picks it up within a few seconds (it waits up to 5 minutes). The
   session key is saved to `data.json`.

### Run

```bash
python -m ytscrobbler
```

See [Usage](#-usage) for all options.

**To get your YouTube Music request headers** (pasted when `auth ytmusic` prompts you):
1. Open a **private/incognito window**, go to [https://music.youtube.com](https://music.youtube.com) and sign in there
2. Open Developer Tools (F12) > Network tab
3. Refresh the page and select any `browse` request to `music.youtube.com`
4. Copy the complete **Request Headers** (they must include `cookie`, `authorization` and `x-goog-authuser`)
5. Paste into the terminal, press Enter then Ctrl-D. This creates `browser.json`

> **Tip:** sign in in a dedicated private window rather than your daily browser
> profile. Your regular sessions keep rotating their token cookies (`*PSIDTS`),
> which expires the copied headers faster. A private window nobody else uses
> stays untouched, so the credentials last noticeably longer.

### Podman/Docker

The application can run in a container: credentials and state (`.env`, `browser.json`, `data.json`) are simply mounted from the host at runtime.

Build the image:

```bash
podman build -t ytmusic-scrobbler .
# Docker: docker build -t ytmusic-scrobbler .
```

Authenticate **on the host** first, so `browser.json` and `data.json` exist before mounting them (see Quick Start):

```bash
python -m ytscrobbler auth ytmusic
python -m ytscrobbler auth lastfm
```

Always pass your timezone with `TZ` (e.g. `-e TZ=Europe/Paris`). Without it the
container runs in UTC, and the script's "today" boundaries shift by a few hours,
which can make it miss or duplicate songs. Set it on every run — do not rely on
`.env`, since `TZ` must be in the environment before Python starts.

#### Test with a dry run

The simplest option is to mount the whole project directory as `/data`.
The `.env`, `browser.json` and `data.json` are then picked up automatically:

```bash
podman run --rm -it \
  -e TZ=Europe/Paris \
  -v "$PWD:/data:Z" \
  ytmusic-scrobbler --dry-run
```

Or mount only what is needed and inject secrets with `--env-file`:

```bash
podman run --rm -it \
  -e TZ=Europe/Paris \
  --env-file .env \
  -v "$PWD/browser.json:/data/browser.json:ro,Z" \
  -v "$PWD/data.json:/data/data.json:Z" \
  ytmusic-scrobbler --dry-run
```

> Replace `Europe/Paris` with your own timezone. 
> Add `:Z` on SELinux systems (Fedora, RHEL), drop it on Docker or macOS.

#### Run for real

Once the dry run looks right, drop `--dry-run`:

```bash
podman run --rm \
  -e TZ=Europe/Paris \
  --env-file .env \
  -v "$PWD/browser.json:/data/browser.json:ro,Z" \
  -v "$PWD/data.json:/data/data.json:Z" \
  ytmusic-scrobbler
```

## 💻 Usage

```text
python -m ytscrobbler [--dry-run] [--since <ISO 8601>] [--until <ISO 8601>]
python -m ytscrobbler auth {ytmusic,lastfm}
```

| Command / option     | Description |
|----------------------|-------------|
| `auth ytmusic`       | Create or refresh YouTube Music credentials (`browser.json`) |
| `auth lastfm`        | Authorize the app on Last.fm and save the session key to `data.json` |
| `--dry-run`          | Fetch and process history without scrobbling or writing `data.json` |
| `--since <datetime>` | Start from this local date/time instead of the last history fetch (manual catch-up). Saved as the new last fetch time unless `--dry-run`. Must not be in the future |
| `--until <datetime>` | Stop at this local date/time instead of now. Must not be in the future nor before `--since` |

Dates are ISO 8601 in local time, date only or date and time (`2026-12-02`,
`2026-12-02T14:30`). A timezone suffix, if any, is ignored.

```bash
# Preview a catch-up run since 9am today
python -m ytscrobbler --dry-run --since 2026-12-02T09:00
```

### Retry queue

New listens are saved in `data.json` before being sent. If sending fails
(network, Last.fm outage, expired session), they stay in a retry queue instead
of being lost. Listens Last.fm rejects (e.g. timestamp older than 14 days) are
only logged and dropped.

The queue is resent automatically on every run, along with the new listens.
While it is not empty after a run, the run exits with code `75`, so a failure
keeps alerting until it is resolved.

## ✨ Features

- **ytmusicapi-based fetching** - History comes from `ytmusicapi.get_history()` (the same API the web player uses), so no fragile HTML parsing
- **Smart timestamp distribution** - Logarithmic spread across the time since your last history fetch, clamped to the current day. First run ever only calibrates position tracking (nothing is scrobbled).
- **Better duplicate detection** - Tracks re-reproductions and position changes
- **Robust error handling** - Categorizes and handles different error types
- **Enhanced logging** - Better visibility into processing and language detection

**⚠️ Considerations:**
- Credentials are Google session cookies, valid only while your browser session lives
- Periodically refresh them with `python -m ytscrobbler auth ytmusic` (the script tells you when they've expired)
- Note: ytmusicapi's long-lived OAuth flow is currently broken upstream ([sigma67/ytmusicapi#813](https://github.com/sigma67/ytmusicapi/issues/813)), hence browser-header auth for now

## 📝 How It Works

1. **Fetches your play history**
2. **Detects today's songs**
3. **First run ever**: records today's songs as a position-tracking baseline, scrobbles nothing
4. **Later runs**: smart position tracking identifies new songs and re-reproductions
5. **Calculates timestamps**: logarithmic spread across the time since your last history fetch, clamped to today
6. **Queues the new listens** in `data.json` with the updated positions
7. **Scrobbles them to Last.fm**: sent and rejected listens leave the queue, failed ones stay queued for the next run

## 🔧 Configuration

### Environment Variables (.env)
```bash
LAST_FM_API=your_lastfm_api_key
LAST_FM_API_SECRET=your_lastfm_api_secret

# Optional: overrides the session key saved in data.json by `auth lastfm`
LASTFM_SESSION=your_session_key
```

### Files Used
| File            | Description |
|-----------------|-------------|
| `.env`          | Last.fm API key and secret |
| `browser.json`  | YouTube Music credentials (created by `auth ytmusic`, keep private) |
| `data.json`     | Today's track positions, last fetch time, retry queue and Last.fm session key (written by `auth lastfm`, keep private) |

## 🐛 Troubleshooting

**❌ "Missing LAST_FM_API or LAST_FM_API_SECRET environment variables"**
- Fill both values in `.env` (see Quick Start)

**❌ "Last.fm is not authenticated. Run `auth lastfm` first."**
- Run `python -m ytscrobbler auth lastfm`. Needed once, or again if `data.json` was deleted

**❌ "YouTube Music credentials not found: browser.json does not exist"**
- Run `python -m ytscrobbler auth ytmusic` to create it (see Quick Start)

**❌ "The following entries are missing in your headers: cookie, x-goog-authuser"**
- You copied headers from the wrong request - pick a `browse` request while signed in

**❌ "authentication failed" / history request returned no data**
- Your `browser.json` credentials have expired - refresh them with `auth ytmusic`
- Sessions typically last days to weeks while you stay logged in in the browser

## ⏰ Automation

You can automate the scrobbler with a cron job or a systemd timer. Any interval works, timing adapts to the real gap between runs.

```bash
# cron example, every 15 minutes
*/15 * * * * cd /path/to/ytmusic-scrobbler && /path/to/python -m ytscrobbler
```

Test with `--dry-run` first to preview a run without committing to Last.fm.

## 🤝 Contributing

Contributions are welcome!

1. Fork the repository
2. Create a feature branch: `git checkout -b feature/amazing-feature`
3. Commit changes: `git commit -m 'Add amazing feature'`
4. Push to branch: `git push origin feature/amazing-feature`
5. Open a Pull Request

## 📄 License

This project is licensed under the MIT License. See the [LICENSE](LICENSE) file for more information.

## 🎵 Enjoy Your Scrobbles!

Scrobble your Youtube Music listening history with last.fm: reliability, and smart smart timestamp handling. 🎶
