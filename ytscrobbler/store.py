import json
from pathlib import Path
from typing import Any, TypedDict, cast, final

from ytscrobbler.models import PendingListen

DATA_JSON_PATH = "data.json"


class StoreData(TypedDict, total=False):
    lastfm_session: str
    last_fetch_at: int
    positions: dict[str, int]
    pending: dict[str, list[PendingListen]]


@final
class DataStore:
    path: Path
    data: StoreData

    @staticmethod
    def default() -> "DataStore":
        return DataStore(Path(DATA_JSON_PATH))

    def __init__(self, path: Path):
        self.path = path
        self.data = self._load()

    def _load(self) -> StoreData:
        if not self.path.is_file():
            return {}
        with open(self.path, "r") as f:
            raw: dict[str, Any] = json.load(f)
        return cast(StoreData, raw)

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False))
        tmp.replace(self.path)

    def pending(self, service_id: str) -> list[PendingListen]:
        return self.data.setdefault("pending", {}).setdefault(service_id, [])
