from datetime import datetime
from typing import Literal

from ytscrobbler import errors, services, ytmusic
from ytscrobbler.collector import ListenCollector
from ytscrobbler.scrobble_utils import log_error, log_info, log_warning
from ytscrobbler.scrobbler import Scrobbler
from ytscrobbler.services import lastfm
from ytscrobbler.store import DataStore

AuthTarget = Literal["ytmusic", "lastfm"]


def sync(
    store: DataStore,
    collector: ListenCollector,
    until: datetime,
    dry_run: bool,
) -> int:
    try:
        scrobblers: list[Scrobbler] = []
        for service in services.get_services(store):
            scrobbler = Scrobbler(store, service, dry_run)
            scrobbler.require_auth()
            scrobblers.append(scrobbler)

        if not scrobblers:
            log_info("No services configured")
            return 0

        services_names = ", ".join(s.service.name for s in scrobblers)
        log_info(f"Will scrobble to: {services_names}")

        new_listens = collector.collect(until)
        for scrobbler in scrobblers:
            scrobbler.enqueue(new_listens)
        log_info(f"{len(new_listens)} new listens queued")

        failure: errors.ScrobblerError | None = None
        for scrobbler in scrobblers:
            try:
                scrobbler.scrobble()
            except errors.ScrobblerError as e:
                log_error(str(e))
                if failure is None or e.failure_type == errors.FailureType.AUTH:
                    failure = e
        if failure is not None:
            return failure.failure_type.exit_code
    except errors.YTMusicAuthError as e:
        ytmusic.handle_authentication_error(e)
        return e.failure_type.exit_code
    except errors.ScrobblerError as e:
        log_error(str(e))
        return e.failure_type.exit_code
    except KeyboardInterrupt:
        log_warning("Interrupted by user")
        return 130
    except Exception as e:
        log_error(f"Unexpected error: {e}")
        return errors.FailureType.UNKNOWN.exit_code
    else:
        return 0


def auth(target: AuthTarget) -> int:
    try:
        if target == "ytmusic":
            ytmusic.refresh_auth()
        elif target == services.Service.LASTFM.value:
            if (service := lastfm.client_from_env()) is None:
                raise errors.ConfigError(
                    "Last.fm service is not configured, set "
                    "LAST_FM_API and LAST_FM_API_SECRET environment variables"
                )
            store = DataStore.default()
            store.data["lastfm_session"] = lastfm.authenticate(service)
            store.save()
    except errors.ScrobblerError as e:
        log_error(str(e))
        return e.failure_type.exit_code
    except KeyboardInterrupt:
        return 130
    return 0
