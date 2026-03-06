from sqlalchemy import select

from zoning.db.init_db import create_all
from zoning.db.session import get_session
from zoning.models import ApprovalPath, Artifact, Citation, DevelopmentStandard, Document, ExtractedFact, ExtractionRun, LandUsePermission, Source, ZoningDistrict
from zoning.services import discover_jurisdictions, extract_jurisdiction, parse_artifact
from zoning.storage.factory import get_storage


def test_parse_and_extract_html_artifact():
    create_all()
    with get_session() as session:
        discover_jurisdictions(session)
        source = session.scalar(select(Source).where(Source.source_type == "planning_homepage"))
        storage = get_storage()
        path = "raw-artifacts/raw/utah/lehi/planning_homepage/2026/03/06/demo/original.html"
        html = b"""<html><head><title>Test Code</title></head><body><h1>R-1 - Residential Zone</h1><p>Townhome conditional use.</p><p>Maximum height is 35 feet.</p><p>Front setback is 20 feet.</p><p>Minimum lot size is 5,000 square feet.</p><p>Parking requirement is 2 spaces per dwelling unit.</p><p>Planning commission approval required.</p></body></html>"""
        storage.write_bytes(path, html)
        artifact = Artifact(
            source_id=source.id,
            fetch_url=source.source_url,
            blob_path_raw=path,
            content_type="text/html",
            content_hash="x",
            fetch_success=True,
            parser_status="pending",
        )
        session.add(artifact)
        session.commit()
        document = parse_artifact(session, artifact.id)
        assert isinstance(document, Document)
        result = extract_jurisdiction(session, source.jurisdiction.slug)
        assert result["districts"] >= 1
        assert session.scalar(select(ZoningDistrict.id)) is not None
        assert session.scalar(select(LandUsePermission.id)) is not None
        assert session.scalar(select(DevelopmentStandard.id)) is not None
        assert session.scalar(select(ApprovalPath.id)) is not None
        assert session.scalar(select(Citation.id)) is not None
        assert session.scalar(select(ExtractionRun.id)) is not None
        assert session.scalar(select(ExtractedFact.id)) is not None
