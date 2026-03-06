from datetime import datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from zoning.db.init_db import create_all
from zoning.db.session import get_session
from zoning.models import Artifact, ChangeHistory, Document, ExtractedFact, MapLayer, Source
from zoning.services import crawl_source, crawl_jurisdiction, discover_jurisdictions, extract_jurisdiction, ingest_map_layers_from_document, parse_artifact


class FakeHttpClient:
    def __init__(self, responses):
        self.responses = responses

    def get(self, url: str):
        payload = self.responses[url]
        return SimpleNamespace(content=payload["content"], headers=payload["headers"], status_code=payload["status_code"])


def test_html_crawl_discovers_child_sources():
    create_all()
    with get_session() as session:
        discover_jurisdictions(session)
        source = session.scalar(select(Source).where(Source.source_type == "planning_homepage"))
        client = FakeHttpClient(
            {
                source.source_url: {
                    "content": (
                        b"<html><body>"
                        b'<a href="/planning/zoning-map.pdf">Zoning Map</a>'
                        b'<a href="/maps/arcgis/rest/services/Zoning/MapServer">ArcGIS REST</a>'
                        b'<a href="https://external.example.com/ignore.pdf">Ignore</a>'
                        b"</body></html>"
                    ),
                    "headers": {"content-type": "text/html"},
                    "status_code": 200,
                }
            }
        )
        crawl_source(session, source, http_client=client)
        urls = {row.source_url for row in session.scalars(select(Source).where(Source.jurisdiction_id == source.jurisdiction_id))}
        assert any(url.endswith("/planning/zoning-map.pdf") for url in urls)
        assert any("MapServer" in url for url in urls)


def test_html_crawl_discovers_uuid_file_pdfs_and_skips_not_found_pages():
    create_all()
    with get_session() as session:
        discover_jurisdictions(session)
        source = session.scalar(select(Source).where(Source.source_type == "planning_homepage"))
        client = FakeHttpClient(
            {
                source.source_url: {
                    "content": (
                        b"<html><head><title>Planning</title></head><body>"
                        b'<a href="/file/1234-uuid">Download City Code</a>'
                        b'<a href="/file/9876-uuid">ADU Code and Requirements</a>'
                        b"</body></html>"
                    ),
                    "headers": {"content-type": "text/html"},
                    "status_code": 200,
                }
            }
        )
        crawl_source(session, source, http_client=client)
        discovered = list(session.scalars(select(Source).where(Source.jurisdiction_id == source.jurisdiction_id, Source.source_type == "municipal_code_pdf")))
        assert len(discovered) >= 2

        not_found_source = Source(
            jurisdiction_id=source.jurisdiction_id,
            source_type="planning_homepage",
            source_url="https://example.gov/missing",
            officiality_status="official",
            format_type="html",
            title="Missing Page",
            crawl_eligibility=True,
        )
        session.add(not_found_source)
        session.commit()
        client.responses[not_found_source.source_url] = {
            "content": b"<html><head><title>Page Not Found</title></head><body><a href='/should-not-exist'>Zoning</a></body></html>",
            "headers": {"content-type": "text/html"},
            "status_code": 404,
        }
        crawl_source(session, not_found_source, http_client=client)
        urls = {row.source_url for row in session.scalars(select(Source).where(Source.jurisdiction_id == source.jurisdiction_id))}
        assert "https://example.gov/should-not-exist" not in urls


def test_recursive_crawl_respects_depth_and_discovers_multihop_sources():
    create_all()
    with get_session() as session:
        discover_jurisdictions(session)
        source = session.scalar(select(Source).where(Source.source_type == "planning_homepage"))
        page1 = source.source_url
        page2 = f"{source.source_url.rstrip('/')}/documents"
        page3 = f"{source.source_url.rstrip('/')}/documents/code"
        client = FakeHttpClient(
            {
                page1: {
                    "content": f'<html><body><a href="{page2}">Planning Documents</a></body></html>'.encode(),
                    "headers": {"content-type": "text/html"},
                    "status_code": 200,
                },
                page2: {
                    "content": f'<html><body><a href="{page3}">Municipal Code</a></body></html>'.encode(),
                    "headers": {"content-type": "text/html"},
                    "status_code": 200,
                },
                page3: {
                    "content": b"<html><body>Code page</body></html>",
                    "headers": {"content-type": "text/html"},
                    "status_code": 200,
                },
            }
        )
        artifacts = crawl_jurisdiction(session, source.jurisdiction.slug, http_client=client, max_depth=2)
        assert len(artifacts) >= 2
        urls = {row.source_url for row in session.scalars(select(Source).where(Source.jurisdiction_id == source.jurisdiction_id))}
        assert page2 in urls
        assert page3 in urls


def test_arcgis_parse_ingests_map_layers():
    create_all()
    with get_session() as session:
        discover_jurisdictions(session)
        source = session.scalar(select(Source).where(Source.source_type == "planning_homepage"))
        arcgis_source = Source(
            jurisdiction_id=source.jurisdiction_id,
            source_type="arcgis_rest",
            source_url="https://example.gov/arcgis/rest/services/Zoning/MapServer?f=json",
            officiality_status="official",
            format_type="arcgis",
            title="ArcGIS Service",
            source_confidence=0.9,
            crawl_eligibility=True,
        )
        session.add(arcgis_source)
        session.commit()
        payload = b'{"mapName":"Zoning","layers":[{"id":0,"name":"Base Zoning","geometryType":"esriGeometryPolygon"}],"fields":[{"name":"ZONE","type":"esriFieldTypeString"}]}'
        artifact = Artifact(
            source_id=arcgis_source.id,
            fetch_url=arcgis_source.source_url,
            blob_path_raw="raw-artifacts/raw/utah/lehi/arcgis_rest/2026/03/06/demo/original.json",
            content_type="application/json",
            content_hash="arcgis1",
            fetched_at=datetime.utcnow(),
            fetch_success=True,
            parser_status="pending",
        )
        from zoning.storage.factory import get_storage

        get_storage().write_bytes(artifact.blob_path_raw, payload)
        session.add(artifact)
        session.commit()
        document = parse_artifact(session, artifact.id)
        created = ingest_map_layers_from_document(session, document.id)
        layer = session.scalar(select(MapLayer).where(MapLayer.source_id == arcgis_source.id))
        assert created == 1
        assert layer is not None
        assert layer.name == "Base Zoning"
        assert "ZONE" in (layer.fields_json or "")


def test_repeated_extraction_marks_prior_facts_stale_and_logs_conflict():
    create_all()
    with get_session() as session:
        discover_jurisdictions(session)
        source = session.scalar(select(Source).where(Source.source_type == "planning_homepage"))
        from zoning.storage.factory import get_storage

        storage = get_storage()
        first_path = "raw-artifacts/raw/utah/lehi/planning_homepage/2026/03/06/a/original.html"
        second_path = "raw-artifacts/raw/utah/lehi/planning_homepage/2026/03/07/b/original.html"
        storage.write_bytes(first_path, b"<html><body><h1>R-1 - Residential Zone</h1><p>Maximum height is 35 feet.</p></body></html>")
        storage.write_bytes(second_path, b"<html><body><h1>R-1 - Residential Zone</h1><p>Maximum height is 40 feet.</p></body></html>")
        first = Artifact(
            source_id=source.id,
            fetch_url=source.source_url,
            blob_path_raw=first_path,
            content_type="text/html",
            content_hash="first",
            fetched_at=datetime.utcnow() - timedelta(days=1),
            fetch_success=True,
            parser_status="pending",
        )
        session.add(first)
        session.commit()
        parse_artifact(session, first.id)
        extract_jurisdiction(session, source.jurisdiction.slug)
        second = Artifact(
            source_id=source.id,
            fetch_url=source.source_url,
            blob_path_raw=second_path,
            content_type="text/html",
            content_hash="second",
            fetched_at=datetime.utcnow(),
            fetch_success=True,
            parser_status="pending",
        )
        session.add(second)
        session.commit()
        parse_artifact(session, second.id)
        extract_jurisdiction(session, source.jurisdiction.slug)
        fresh_facts = list(session.scalars(select(ExtractedFact).where(ExtractedFact.stale.is_(False))))
        assert fresh_facts
        assert all(f.document_id is not None for f in fresh_facts)
        assert any((f.value_text == "40.0" or f.value_numeric == 40.0) for f in fresh_facts)
        stale_facts = list(session.scalars(select(ExtractedFact).where(ExtractedFact.stale.is_(True))))
        changes = list(session.scalars(select(ChangeHistory).where(ChangeHistory.change_type == "conflicting_fact")))
        assert stale_facts
        assert changes


def test_parse_links_superseded_documents_and_records_text_diff():
    create_all()
    with get_session() as session:
        discover_jurisdictions(session)
        source = session.scalar(select(Source).where(Source.source_type == "planning_homepage"))
        from zoning.storage.factory import get_storage

        storage = get_storage()
        first_path = "raw-artifacts/raw/utah/lehi/planning_homepage/2026/03/06/v1/original.html"
        second_path = "raw-artifacts/raw/utah/lehi/planning_homepage/2026/03/07/v2/original.html"
        storage.write_bytes(first_path, b"<html><head><title>Version 1</title></head><body><p>One</p></body></html>")
        storage.write_bytes(second_path, b"<html><head><title>Version 2</title></head><body><p>Two</p></body></html>")
        first = Artifact(source_id=source.id, fetch_url=source.source_url, blob_path_raw=first_path, content_type="text/html", content_hash="v1", fetch_success=True, parser_status="pending", fetched_at=datetime.utcnow() - timedelta(days=1))
        second = Artifact(source_id=source.id, fetch_url=source.source_url, blob_path_raw=second_path, content_type="text/html", content_hash="v2", fetch_success=True, parser_status="pending", fetched_at=datetime.utcnow())
        session.add(first)
        session.add(second)
        session.commit()
        doc1 = parse_artifact(session, first.id)
        doc2 = parse_artifact(session, second.id)
        session.refresh(doc2)
        assert isinstance(doc1, Document)
        assert doc2.supersedes_document_id == doc1.id
        changes = list(session.scalars(select(ChangeHistory).where(ChangeHistory.document_id_new == doc2.id)))
        assert any(change.change_type == "title_changed" for change in changes)
        assert any(change.change_type == "section_text_changed" for change in changes)
