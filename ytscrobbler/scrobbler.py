import copy
from collections.abc import Sequence
from typing import final

from ytscrobbler import services
from ytscrobbler.errors import (
    AuthError,
    FailureType,
    PendingListensError,
)
from ytscrobbler.models import PendingListen, Track
from ytscrobbler.scrobble_utils import (
    categorize_error,
    format_ts,
    log_error,
    log_info,
)
from ytscrobbler.store import DataStore


@final
class Scrobbler:
    def __init__(
        self,
        store: DataStore,
        service: services.ServiceProtocol,
        dry_run: bool = False,
    ):
        self.service = service
        self._store = store
        self._dry_run = dry_run
        self._auth_failed = False

    def queue(self) -> list[PendingListen]:
        """Returns a copy of the listens queue."""
        return list(self._store.pending(self.service.id))

    def enqueue(self, listens: Sequence[PendingListen]) -> None:
        self._store.pending(self.service.id).extend(copy.deepcopy(listens))
        if not self._dry_run:
            self._store.save()

    def require_auth(self) -> None:
        if not self.service.is_authenticated():
            raise AuthError(f"{self.service.name} is not authenticated.")

    def scrobble(self) -> None:
        listens = self.queue()

        if self._dry_run:
            self._log_dry_run(listens)
            return

        scrobbled = 0
        batch_size = self.service.batch_size

        for i in range(0, len(listens), batch_size):
            batch = listens[i : i + batch_size]
            for listen in batch:
                listen["attempts"] += 1

            try:
                self.service.scrobble(batch)
            except Exception as e:
                failure_type = categorize_error(e)
                log_error(
                    f"{self.service.name}: Failed to scrobble {len(batch)} songs: {e} ({failure_type.value})"
                )
                for listen in batch:
                    listen["error"] = f"(code: {failure_type.value}) {e}"
                if failure_type == FailureType.AUTH:
                    self._auth_failed = True
            else:
                for listen in batch:
                    track = Track(listen["track"])
                    log_info(f'Scrobbled: "{track.title}" by {track.artist}')
                scrobbled += len(batch)
                done = {id(listen) for listen in batch}
                pending = self._store.pending(self.service.id)
                pending[:] = [l for l in pending if id(l) not in done]

            self._store.save()

            if self._auth_failed:
                break

        if listens:
            log_info(
                f"{self.service.name}: Run complete: {scrobbled}/{len(listens)} scrobbled"
            )

        self._check_queue()

    def _check_queue(self) -> None:
        if self._auth_failed:
            raise AuthError(
                "Scrobbling aborted after an authentication error. "
                f"Check {self.service.name} authentication."
            )
        if queue := self.queue():
            raise PendingListensError(
                f"{len(queue)} listens pending for {self.service.name}."
            )

    def _log_dry_run(self, listens: Sequence[PendingListen]) -> None:
        for listen in listens:
            track = Track(listen["track"])
            suffix = (
                f" (retry, {listen['attempts']} attempts, last error: {listen['error']})"
                if listen["attempts"]
                else ""
            )
            log_info(
                f"[DRY RUN] {self.service.name}: Would scrobble {format_ts(listen['timestamp'])} "
                f'"{track.title}" by {track.artist}{suffix}'
            )
        log_info(
            f"[DRY RUN] {self.service.name}: {len(listens)} listens would be scrobbled"
        )
