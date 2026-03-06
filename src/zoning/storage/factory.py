from zoning.config.settings import get_settings
from zoning.storage.base import StorageBackend
from zoning.storage.local import LocalStorageBackend


def get_storage() -> StorageBackend:
    settings = get_settings()
    if settings.storage_backend == "azure_blob":
        from zoning.storage.azure_blob import AzureBlobStorageBackend

        if not settings.azure_blob_connection_string:
            raise ValueError("azure blob storage selected but no connection string configured")
        return AzureBlobStorageBackend(settings.azure_blob_connection_string)
    return LocalStorageBackend(settings.local_storage_root)
