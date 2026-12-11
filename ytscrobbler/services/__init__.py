from collections.abc import Callable, Sequence

from ytscrobbler.services import koito, lastfm, listenbrainz
from ytscrobbler.services.types import Service, ServiceProtocol
from ytscrobbler.store import DataStore, StoreData

ServiceBuilder = Callable[[StoreData], ServiceProtocol | None]

BUILDERS: dict[Service, ServiceBuilder] = {
    Service.LASTFM: lambda s: lastfm.client_from_env(s.get("lastfm_session")),
    Service.LISTENBRAINZ: lambda _: listenbrainz.client_from_env(),
    Service.KOITO: lambda _: koito.client_from_env(),
}


def get_services(store: DataStore) -> Sequence[ServiceProtocol]:
    services: list[ServiceProtocol] = []
    for builder in BUILDERS.values():
        if (service := builder(store.data)) is not None:
            services.append(service)
    return services
