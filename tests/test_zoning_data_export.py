from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select

from zoning.db.init_db import create_all
from zoning.db.session import get_session
from zoning.exports.zoning_data import (
    _extract_arcgis_item_ids,
    _item_matches_jurisdiction,
    _resolve_arcgis_item_to_service_urls,
    default_utah_municipality_slugs,
    run_zoning_data_package,
)
from zoning.models import Artifact, Source
from zoning.services import discover_jurisdictions
from zoning.storage.factory import get_storage


class FakeHttpClient:
    def __init__(self, responses):
        self.responses = responses

    def get(self, url: str):
        payload = self.responses[url]
        return SimpleNamespace(content=payload["content"], headers=payload.get("headers", {}), status_code=payload.get("status_code", 200))


def test_run_zoning_data_package_exports_geojson_and_zoning_code(tmp_path: Path):
    create_all()
    with get_session() as session:
        discover_jurisdictions(session)
        jurisdiction_slug = "lehi"
        planning_source = session.scalar(
            select(Source).where(Source.jurisdiction.has(slug=jurisdiction_slug), Source.source_type == "planning_homepage")
        )
        storage = get_storage()
        html_path = "raw-artifacts/raw/utah/lehi/planning_homepage/2026/03/11/demo/original.html"
        html = (
            b"<html><body><h1>R-1 - Residential Zone</h1>"
            b"<p>Maximum height is 35 feet.</p>"
            b"<p>Minimum lot size is 10,000 square feet.</p>"
            b"<p>Foothills Overlay Zone standards apply.</p>"
            b"</body></html>"
        )
        storage.write_bytes(html_path, html)
        session.add(
            Artifact(
                source_id=planning_source.id,
                fetch_url=planning_source.source_url,
                blob_path_raw=html_path,
                content_type="text/html",
                content_hash="planning-html",
                fetched_at=datetime.utcnow(),
                fetch_success=True,
                parser_status="pending",
            )
        )
        arcgis_source = Source(
            jurisdiction_id=planning_source.jurisdiction_id,
            source_type="arcgis_rest",
            source_url="https://example.gov/arcgis/rest/services/Zoning/MapServer",
            officiality_status="official",
            format_type="arcgis",
            title="Zoning GIS",
            source_confidence=0.9,
            crawl_eligibility=True,
        )
        session.add(arcgis_source)
        session.commit()

        client = FakeHttpClient(
            {
                "https://example.gov/arcgis/rest/services/Zoning/MapServer?f=json": {
                    "content": b'{"layers":[{"id":0,"name":"Zoning Districts"}]}',
                },
                "https://example.gov/arcgis/rest/services/Zoning/MapServer/0?f=json": {
                    "content": b'{"name":"Zoning Districts","geometryType":"esriGeometryPolygon","extent":{"spatialReference":{"wkid":4326}}}',
                },
                "https://example.gov/arcgis/rest/services/Zoning/MapServer/0/query?where=1%3D1&outFields=*&returnGeometry=true&outSR=4326&resultRecordCount=2000&f=geojson": {
                    "content": b'{"type":"FeatureCollection","features":[{"type":"Feature","geometry":{"type":"Polygon","coordinates":[[[-111.8,40.3],[-111.7,40.3],[-111.7,40.2],[-111.8,40.2],[-111.8,40.3]]]},"properties":{"ZONE":"R-1"}}]}',
                },
            }
        )

        output_dir = tmp_path / "zoning_data"
        result = run_zoning_data_package(
            session,
            slugs=[jurisdiction_slug],
            output_root=output_dir,
            crawl=False,
            http_client=client,
        )
        city_dir = output_dir / "lehi"
        assert result["municipalities"][0]["city"] == "Lehi"
        assert (city_dir / "zoning_layers.geojson").exists()
        assert (city_dir / "parcel_layers.geojson").exists()
        assert (city_dir / "overlays.geojson").exists()
        assert (city_dir / "zoning_code.json").exists()
        zoning_code = (city_dir / "zoning_code.json").read_text(encoding="utf-8")
        assert "R-1" in zoning_code
        assert "Overlay" in zoning_code


def test_default_utah_municipality_slugs_returns_requested_limit():
    create_all()
    with get_session() as session:
        discover_jurisdictions(session)
        slugs = default_utah_municipality_slugs(session, limit=10)
        assert len(slugs) == 10


def test_arcgis_webmap_item_resolution_finds_operational_layer_urls():
    item_id = "0123456789abcdef0123456789abcdef"
    client = FakeHttpClient(
        {
            f"https://example.maps.arcgis.com/sharing/rest/content/items/{item_id}?f=json": {
                "content": b'{"id":"0123456789abcdef0123456789abcdef","type":"Web Map"}',
            },
            f"https://example.maps.arcgis.com/sharing/rest/content/items/{item_id}/data?f=json": {
                "content": (
                    b'{"operationalLayers":['
                    b'{"url":"https://services.example.gov/arcgis/rest/services/Zoning/FeatureServer/0"},'
                    b'{"url":"https://services.example.gov/arcgis/rest/services/Parcels/MapServer"}'
                    b']}'
                ),
            },
        }
    )
    urls = _resolve_arcgis_item_to_service_urls(f"https://example.maps.arcgis.com/home/item.html?id={item_id}", client)
    assert any("FeatureServer/0" in url for url in urls)
    assert any("Parcels/MapServer" in url for url in urls)


def test_extract_arcgis_item_ids_parses_item_links():
    ids = _extract_arcgis_item_ids(
        "https://example.maps.arcgis.com/home/item.html?id=0123456789abcdef0123456789abcdef"
    )
    assert ids == ["0123456789abcdef0123456789abcdef"]


def test_item_match_requires_city_name_and_utah_context():
    lehi_item = {
        "title": "Lehi City Zoning",
        "snippet": "Utah zoning districts",
        "url": "https://services5.arcgis.com/example/FeatureServer",
        "tags": ["utah", "zoning"],
    }
    lehigh_item = {
        "title": "Lehigh Valley Zoning",
        "snippet": "Pennsylvania data",
        "url": "https://services5.arcgis.com/example/FeatureServer",
        "tags": ["pennsylvania", "zoning"],
    }
    assert _item_matches_jurisdiction(lehi_item, "Lehi")
    assert not _item_matches_jurisdiction(lehigh_item, "Lehi")
