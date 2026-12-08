from collections.abc import Sequence
from typing import final

from ytscrobbler import lastfm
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
    log_warning,
)
from ytscrobbler.store import DataStore


@final
class Scrobbler:
    def __init__(
        self,
        store: DataStore,
        lastfm_client: lastfm.LastFmClient,
        dry_run: bool = False,
    ):
        self._store = store
        self._lastfm = lastfm_client
        self._dry_run = dry_run
        self._auth_failed = False

    @property
    def service_id(self) -> str:
        return self._lastfm.id

    def queue(self) -> list[PendingListen]:
        """Returns a copy of the listens queue."""
        return list(self._store.pending(self.service_id))

    def enqueue(self, listens: Sequence[PendingListen]) -> None:
        self._store.pending(self.service_id).extend(listens)
        if not self._dry_run:
            self._store.save()

    def require_auth(self) -> None:
        if not self._lastfm.is_authenticated:
            raise AuthError("Last.fm is not authenticated. Run `auth lastfm` first.")

    def scrobble(self) -> None:
        listens = self.queue()

        if self._dry_run:
            self._log_dry_run(listens)
            return

        scrobbled = 0
        batch_size = self._lastfm.batch_size

        for i in range(0, len(listens), batch_size):
            batch = listens[i : i + batch_size]
            for listen in batch:
                listen["attempts"] += 1

            try:
                results = self._lastfm.scrobble(batch)
            except Exception as e:
                failure_type = categorize_error(e)
                log_error(
                    f"Failed to scrobble {len(batch)} songs: {e} ({failure_type.value})"
                )
                for listen in batch:
                    listen["error"] = f"(code: {failure_type.value}) {e}"
                if failure_type == FailureType.AUTH:
                    self._auth_failed = True
            else:
                for listen, result in zip(batch, results, strict=True):
                    scrobbled += self._report(Track(listen["track"]), result)
                done = {id(listen) for listen in batch}
                pending = self._store.pending(self.service_id)
                pending[:] = [l for l in pending if id(l) not in done]

            self._store.save()

            if self._auth_failed:
                break

        if listens:
            log_info(f"Run complete: {scrobbled}/{len(listens)} scrobbled")

        self._check_queue()

    def _check_queue(self) -> None:
        if self._auth_failed:
            raise AuthError(
                "Scrobbling aborted after an authentication error. Run `auth lastfm`."
            )
        if queue := self.queue():
            raise PendingListensError(
                f"{len(queue)} listens pending for {self._lastfm.name}."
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
                f"[DRY RUN] Would scrobble {format_ts(listen['timestamp'])} "
                f'"{track.title}" by {track.artist}{suffix}'
            )
        print()
        log_info(f"[DRY RUN] {len(listens)} listens would be scrobbled")

    @staticmethod
    def _report(song: Track, result: lastfm.ScrobbleResult) -> bool:
        """Log the outcome of one scrobble. Returns True if it was accepted."""
        if result.is_corrected:
            log_warning(
                f'Last.fm corrected "{song.title}" by {song.artist} -> '
                f'"{result.corrected_track or song.title}" by '
                f'"{result.corrected_artist or song.artist}"'
            )
        if result.ignored_message:
            log_warning(
                f'Last.fm ignored "{song.title}" by {song.artist}: '
                f"{result.ignored_message}"
            )
        if result.accepted:
            log_info(f'Scrobbled: "{song.title}" by {song.artist}')
        else:
            log_info(f'FAILED: "{song.title}" by {song.artist} (Last.fm rejected)')
        return result.accepted
