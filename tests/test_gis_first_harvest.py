from pathlib import Path
from types import SimpleNamespace

from zoning.exports.gis_first_harvest import (
    ArcGISDiscoveryClient,
    _build_layer_manifest,
    _classify_layer_category,
    _count_labels,
    _heuristic_manifest_scores,
    _portal_candidates_for_city,
    _validate_layer_for_city,
)


class FakeHttpClient:
    def __init__(self, payload_map):
        self.payload_map = payload_map

    def get(self, url: str):
        payload = self.payload_map[url]
        return SimpleNamespace(content=payload.encode("utf-8"), headers={"content-type": "application/json"}, status_code=200)


def test_arcgis_client_cache_roundtrip(tmp_path: Path):
    url = "https://www.arcgis.com/sharing/rest/search?f=json&q=test"
    payload = '{"results":[{"id":"abc"}]}'
    client = ArcGISDiscoveryClient(cache_dir=tmp_path, timeout_client=FakeHttpClient({url: payload}))
    first = client.get_json(url)
    assert first and first["results"][0]["id"] == "abc"
    client2 = ArcGISDiscoveryClient(cache_dir=tmp_path, timeout_client=FakeHttpClient({}))
    second = client2.get_json(url)
    assert second and second["results"][0]["id"] == "abc"


def test_layer_category_detection():
    assert _classify_layer_category("Zoning Districts", []) == "zoning"
    assert _classify_layer_category("Flood Overlay", []) == "overlay"
    assert _classify_layer_category("Parcels", []) == "parcel"


def test_validation_accepts_city_match_without_bbox():
    city = SimpleNamespace(name="Lehi")
    layer = {
        "layer_name": "Lehi Zoning",
        "layer_meta": {"description": "Lehi zoning layer"},
        "features": [{"properties": {"CITY": "LEHI"}}],
        "bbox": None,
    }
    assert _validate_layer_for_city(layer, city, city_boundary_bbox=None)


def test_validation_rejects_partial_city_name_match():
    city = SimpleNamespace(name="Lehi", county_name="Utah")
    layer = {
        "layer_name": "Lehigh Zoning",
        "layer_meta": {"description": "Lehigh Valley zoning layer"},
        "features": [{"properties": {"CITY": "LEHIGH"}}],
        "bbox": None,
    }
    assert not _validate_layer_for_city(layer, city, city_boundary_bbox=None)


def test_portal_candidates_include_county_hints():
    city = SimpleNamespace(
        slug="south-jordan",
        name="South Jordan",
        county_name="Salt Lake",
        official_website_url="https://www.sjc.utah.gov",
    )
    candidates = _portal_candidates_for_city(city)
    assert "https://maps.slco.org" in candidates
    assert "https://sjc.maps.arcgis.com" in candidates


def test_build_manifest_and_heuristic_scores():
    city = SimpleNamespace(name="Lehi", county_name="Utah")
    layer = {
        "source_layer": "https://example/FeatureServer/0",
        "layer_name": "Zoning Districts",
        "fields": [{"name": "ZONE_CODE"}, {"name": "DISTRICT"}],
        "features": [{"properties": {"ZONE_CODE": "R-1", "CITY": "LEHI"}}],
        "feature_count": 1,
        "bbox": [-112.0, 40.0, -111.0, 41.0],
        "category": "zoning",
        "metadata_owner": "lehi",
        "layer_meta": {"geometryType": "esriGeometryPolygon"},
    }
    manifest = _build_layer_manifest(city, layer)
    assert manifest["city"] == "Lehi"
    assert manifest["layer_name"] == "Zoning Districts"
    scored = _heuristic_manifest_scores([manifest])
    assert scored[0]["label"] == "core_zoning"


def test_count_labels():
    rows = [
        {"label": "core_zoning"},
        {"label": "core_zoning"},
        {"label": "overlay_regulatory"},
    ]
    counts = _count_labels(rows)
    assert counts["core_zoning"] == 2
    assert counts["overlay_regulatory"] == 1
