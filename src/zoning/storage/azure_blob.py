from typing import Optional

from azure.storage.blob import BlobServiceClient

from zoning.storage.base import StorageBackend, StoredObject


class AzureBlobStorageBackend(StorageBackend):
    def __init__(self, connection_string: str):
        self.client = BlobServiceClient.from_connection_string(connection_string)

    def write_bytes(self, path: str, content: bytes, metadata: Optional[dict[str, str]] = None) -> StoredObject:
        container, blob_name = path.split("/", 1)
        blob = self.client.get_blob_client(container=container, blob=blob_name)
        blob.upload_blob(content, overwrite=True, metadata=metadata or {})
        return StoredObject(path=path, size=len(content))

    def read_bytes(self, path: str) -> bytes:
        container, blob_name = path.split("/", 1)
        return self.client.get_blob_client(container=container, blob=blob_name).download_blob().readall()

    def exists(self, path: str) -> bool:
        container, blob_name = path.split("/", 1)
        return self.client.get_blob_client(container=container, blob=blob_name).exists()
