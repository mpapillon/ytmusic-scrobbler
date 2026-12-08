import argparse
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from ytscrobbler import (
    lastfm,
    ytmusic,
)
from ytscrobbler.collector import ListenCollector
from ytscrobbler.errors import (
    FailureType,
    ScrobblerError,
    YTMusicAuthError,
)
from ytscrobbler.scrobble_utils import (
    format_ts,
    log_error,
    log_info,
    log_warning,
)
from ytscrobbler.scrobbler import Scrobbler
from ytscrobbler.store import DataStore
from ytscrobbler.sync import sync

AuthTarget = Literal["ytmusic", "lastfm"]


@dataclass(frozen=True, slots=True)
class Args:
    dry_run: bool
    since: datetime | None
    until: datetime | None
    auth_target: AuthTarget | None
    command: Literal["run", "auth"]


def _local_iso_datetime(value: str) -> datetime:
    """
    Parse an ISO 8601 date/datetime as local time (tz info dropped).
    Raises ArgumentTypeError on bad format.
    """
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"Invalid ISO 8601 datetime: {value!r}"
        ) from None
    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)
    return parsed


def _auth(target: AuthTarget) -> int:
    try:
        if target == "ytmusic":
            ytmusic.refresh_auth()
        elif target == "lastfm":
            store = DataStore.default()
            store.data["lastfm_session"] = lastfm.authenticate(lastfm.client_from_env())
            store.save()
    except ScrobblerError as e:
        log_error(str(e))
        return e.failure_type.exit_code
    except KeyboardInterrupt:
        return 130
    return 0


def _lastfm_client(store: DataStore) -> lastfm.LastFmClient:
    return lastfm.client_from_env(
        os.environ.get("LASTFM_SESSION") or store.data.get("lastfm_session")
    )


def _add_commands_parser(parser: argparse.ArgumentParser) -> None:
    subparsers = parser.add_subparsers(dest="command", title="commands")
    auth_parser = subparsers.add_parser(
        "auth",
        help="Authenticate a service",
        description="Authenticate a service.",
    )
    auth_parser.add_argument(
        "target",
        choices=["ytmusic", "lastfm"],
        help="Service to authenticate",
    )


def _parse_args() -> Args:
    parser = argparse.ArgumentParser(description="YouTube Music Last.fm Scrobbler")

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and process history without actually scrobbling to Last.fm or saving any state",
    )
    parser.add_argument(
        "--since",
        type=_local_iso_datetime,
        metavar="<ISO 8601>",
        help="Start scrobbling from this local date/time instead of the last history fetch (manual catch-up). "
        "Persisted as the new last fetch time unless --dry-run. Must not be in the future",
    )
    parser.add_argument(
        "--until",
        type=_local_iso_datetime,
        metavar="<ISO 8601>",
        help="Stop scrobbling at this local date/time instead of now. Must not be in the future",
    )

    _add_commands_parser(parser)
    ns = parser.parse_args()

    return Args(
        dry_run=ns.dry_run,
        since=ns.since,
        until=ns.until,
        auth_target=ns.target if ns.command == "auth" else None,
        command=ns.command or "run",
    )


def main() -> int:
    args = _parse_args()

    if args.auth_target:
        return _auth(args.auth_target)

    until = datetime.now()

    try:
        if args.until:
            if args.until > until:
                log_error("'--until' must be in the past")
                return FailureType.CONFIG.exit_code
            until = args.until
            log_info(f"Scrobbling to time: {until}")

        store = DataStore.default()

        if args.since:
            since = args.since
            if since > until:
                log_error("'--since' must not be after '--until' (or now)")
                return FailureType.CONFIG.exit_code
            since_ts = int(since.timestamp())
            old = store.data.get("last_fetch_at")
            store.data["last_fetch_at"] = since_ts
            if args.dry_run:
                log_info(
                    f"[DRY RUN] Would set last_fetch_at: {format_ts(old)} -> {format_ts(since_ts)}"
                )
            else:
                store.save()
                log_info(
                    f"last_fetch_at manually set: {format_ts(old)} -> {format_ts(since_ts)}"
                )

        scrobbler = Scrobbler(store, _lastfm_client(store), dry_run=args.dry_run)
        collector = ListenCollector(store, ytmusic.YTMusicClient(), args.dry_run)
        sync(collector, scrobbler, until)
        return 0
    except YTMusicAuthError as e:
        ytmusic.handle_authentication_error(e)
        return e.failure_type.exit_code
    except ScrobblerError as e:
        log_error(str(e))
        return e.failure_type.exit_code
    except KeyboardInterrupt:
        log_warning("Interrupted by user")
        return 130
    except Exception as e:
        log_error(f"Unexpected error: {e}")
        return FailureType.UNKNOWN.exit_code


if __name__ == "__main__":
    sys.exit(main())
