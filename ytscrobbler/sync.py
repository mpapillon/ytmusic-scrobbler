from datetime import datetime

from ytscrobbler.collector import ListenCollector
from ytscrobbler.scrobble_utils import log_info
from ytscrobbler.scrobbler import Scrobbler


def sync(collector: ListenCollector, scrobbler: Scrobbler, until: datetime) -> None:
    scrobbler.require_auth()

    new_listens = collector.collect(until)
    scrobbler.enqueue(new_listens)
    log_info(f"{len(new_listens)} new listens queued")

    scrobbler.scrobble()
