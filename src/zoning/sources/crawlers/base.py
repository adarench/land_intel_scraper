from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Optional

from zoning.models import Artifact, CrawlRun, Jurisdiction, Source
from zoning.storage.base import StorageBackend
from zoning.utils.hashing import sha256_bytes
from zoning.utils.http import HttpClient


@dataclass
class CrawlResult:
    artifact: Artifact
    crawl_run: CrawlRun


class BaseCrawler:
    source_types: tuple[str, ...] = ()

    def __init__(self, storage: StorageBackend, http_client: Optional[HttpClient] = None):
        self.storage = storage
        self.http_client = http_client or HttpClient()

    def supports(self, source_type: str) -> bool:
        return source_type in self.source_types

    def crawl(self, session, source: Source) -> CrawlResult:
        crawl_run = CrawlRun(source_id=source.id, status="running")
        session.add(crawl_run)
        session.commit()
        try:
            response = self.http_client.get(source.source_url)
            artifact = self._persist_artifact(session, source, response.content, response.headers, response.status_code)
            crawl_run.status = "success"
            crawl_run.artifact_count = 1
            return CrawlResult(artifact=artifact, crawl_run=crawl_run)
        except Exception as exc:
            artifact = Artifact(
                source_id=source.id,
                fetch_url=source.source_url,
                blob_path_raw="",
                content_hash=sha256_bytes(str(exc).encode("utf-8")),
                fetched_at=datetime.utcnow(),
                fetch_success=False,
                parser_status="pending",
            )
            session.add(artifact)
            crawl_run.status = "failed"
            crawl_run.error_count = 1
            crawl_run.notes = str(exc)
            return CrawlResult(artifact=artifact, crawl_run=crawl_run)
        finally:
            crawl_run.end_time = datetime.utcnow()
            session.commit()

    def _persist_artifact(self, session, source: Source, content: bytes, headers: dict, status_code: int) -> Artifact:
        now = datetime.utcnow()
        jurisdiction = source.jurisdiction or session.get(Jurisdiction, source.jurisdiction_id)
        artifact_id = sha256_bytes(content)[:12]
        extension = self.extension_for(source.format_type, headers.get("content-type", ""))
        blob_path = str(
            PurePosixPath(
                "raw-artifacts",
                "raw",
                "utah",
                jurisdiction.slug if jurisdiction else "unknown",
                source.source_type,
                f"{now:%Y}",
                f"{now:%m}",
                f"{now:%d}",
                artifact_id,
                f"original.{extension}",
            )
        )
        self.storage.write_bytes(
            blob_path,
            content,
            metadata={
                "jurisdiction_slug": jurisdiction.slug if jurisdiction else "unknown",
                "source_type": source.source_type,
                "artifact_id": artifact_id,
                "fetched_at": now.isoformat(),
            },
        )
        artifact = Artifact(
            source_id=source.id,
            fetch_url=source.source_url,
            blob_path_raw=blob_path,
            content_type=headers.get("content-type"),
            http_status=status_code,
            etag=headers.get("etag"),
            last_modified_header=headers.get("last-modified"),
            content_hash=sha256_bytes(content),
            fetched_at=now,
            fetch_success=True,
            parser_status="pending",
        )
        session.add(artifact)
        session.commit()
        return artifact

    @staticmethod
    def extension_for(format_type: str, content_type: str) -> str:
        if "pdf" in content_type or format_type == "pdf":
            return "pdf"
        if "json" in content_type or format_type in {"arcgis", "json"}:
            return "json"
        return "html"
