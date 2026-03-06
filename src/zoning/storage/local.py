from pathlib import Path

from typing import Optional

from zoning.storage.base import StorageBackend, StoredObject, ensure_parent


class LocalStorageBackend(StorageBackend):
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def write_bytes(self, path: str, content: bytes, metadata: Optional[dict[str, str]] = None) -> StoredObject:
        full_path = self.root / path
        ensure_parent(full_path)
        full_path.write_bytes(content)
        if metadata:
            meta_path = full_path.with_suffix(full_path.suffix + ".meta.json")
            meta_path.write_text(__import__("json").dumps(metadata, indent=2), encoding="utf-8")
        return StoredObject(path=path, size=len(content))

    def read_bytes(self, path: str) -> bytes:
        return (self.root / path).read_bytes()

    def exists(self, path: str) -> bool:
        return (self.root / path).exists()
