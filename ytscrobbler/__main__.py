import argparse
import sys
from datetime import datetime
from pathlib import Path

from ytscrobbler import (
    DATA_JSON_PATH,
    ytmusic,
)
from ytscrobbler.errors import (
    ConfigError,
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


def _parse_local_iso(value: str) -> datetime:
    """Parse an ISO 8601 date/datetime as local time (tz info dropped). Raises ConfigError on bad format."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ConfigError(f"Invalid ISO 8601 datetime: {value!r}") from None
    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)
    return parsed


def main() -> int:
    """Main entry point"""
    parser = argparse.ArgumentParser(
        description="Standalone YouTube Music Last.fm Scrobbler"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and process history without actually scrobbling to Last.fm or updating the local database",
    )
    parser.add_argument(
        "--to-datetime",
        metavar="<ISO 8601>",
        help="Scrobble to the specified datetime (ISO 8601 format)",
    )
    parser.add_argument(
        "-l",
        "--login",
        action="store_true",
        help="Interactively paste YouTube Music request headers to refresh credentials (nothing is scrobbled)",
    )
    parser.add_argument(
        "--set-last-success",
        metavar="<ISO 8601>",
        help="Manually set run_state.last_success_at before the run (manual catch-up). Rejected if in the future",
    )
    args = parser.parse_args()

    if args.login:
        try:
            ytmusic.refresh_auth()
        except ConfigError as e:
            log_error(str(e))
            return 78
        return 0

    to_datetime = datetime.now()

    try:
        if args.to_datetime:
            parsed = _parse_local_iso(args.to_datetime)
            if parsed > to_datetime:
                log_error("to_datetime must be in the past")
                return 78
            to_datetime = parsed
            log_info(f"Scrobbling to time: {to_datetime}")

        store = DataStore(Path(DATA_JSON_PATH))

        anchor_override: int | None = None
        if args.set_last_success:
            anchor = _parse_local_iso(args.set_last_success)
            if anchor > to_datetime:
                log_error("--set-last-success must be in the past")
                return 78
            anchor_override = int(anchor.timestamp())
            old = store.last_success_at
            if args.dry_run:
                log_info(
                    f"[DRY RUN] Would set last_success_at: {format_ts(old)} -> {format_ts(anchor_override)} "
                    f"(not written, using in memory for this run)"
                )
            else:
                store.last_success_at = anchor_override
                store.save()
                log_info(
                    f"last_success_at manually set: {format_ts(old)} -> {format_ts(anchor_override)}"
                )

        ytm_client = ytmusic.YTMusicClient()
        process = Scrobbler(
            store,
            ytm_client,
            to_datetime,
            dry_run=args.dry_run,
            anchor_override=anchor_override,
        )
        process.execute()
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
