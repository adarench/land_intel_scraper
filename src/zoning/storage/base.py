from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union


@dataclass
class StoredObject:
    path: str
    size: int


class StorageBackend:
    def write_bytes(self, path: str, content: bytes, metadata: Optional[dict[str, str]] = None) -> StoredObject:
        raise NotImplementedError

    def write_json(self, path: str, payload: Union[dict, list], metadata: Optional[dict[str, str]] = None) -> StoredObject:
        content = json.dumps(payload, indent=2, default=str).encode("utf-8")
        return self.write_bytes(path, content, metadata=metadata)

    def read_bytes(self, path: str) -> bytes:
        raise NotImplementedError

    def exists(self, path: str) -> bool:
        raise NotImplementedError


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
