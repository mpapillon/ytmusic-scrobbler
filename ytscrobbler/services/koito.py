import os

from ytscrobbler.errors import ConfigError
from ytscrobbler.services.listenbrainz import ListenBrainzClient
from ytscrobbler.services.types import Service

API_ENDPOINT = "/apis/listenbrainz"


def client_from_env() -> ListenBrainzClient | None:
    token = os.environ.get("KOITO_TOKEN")
    api_url = os.environ.get("KOITO_API_URL")
    if not token and not api_url:
        return None
    if not token or not api_url:
        raise ConfigError(
            "To enable Koito service, KOITO_API_URL and KOITO_TOKEN"
            "environment variables should be provided"
        )
    return ListenBrainzClient(
        token,
        api_base=api_url.rstrip("/") + API_ENDPOINT,
        id=Service.KOITO,
        name="Koito",
    )
