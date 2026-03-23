from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import parse_qs, urlencode, urlparse

from sqlalchemy import select

from zoning.models import (
    Artifact,
    DevelopmentStandard,
    Document,
    ExtractedFact,
    Jurisdiction,
    MapLayer,
    Source,
    ZoningDistrict,
    ZoningOverlay,
)
from zoning.services import crawl_jurisdiction, extract_jurisdiction, parse_jurisdiction
from zoning.sources.discover.seeds import PRIORITY_UTAH_JURISDICTIONS
from zoning.storage.factory import get_storage
from zoning.utils.http import HttpClient
from zoning.utils.slug import slugify


ARCGIS_URL_RE = re.compile(
    r"https?://[A-Za-z0-9.\-]+/(?:arcgis|server)/(?:rest/)?services/[A-Za-z0-9_\-./ ]+/(?:MapServer|FeatureServer)(?:/\d+)?",
    re.I,
)
ARCGIS_ITEM_ID_RE = re.compile(r"(?:[?&]id=|/items/)([a-f0-9]{32})", re.I)
ZONING_TERMS = ("zoning", "land use", "zone district", "future land use")
PARCEL_TERMS = ("parcel", "cadastre", "apn", "tax lot")
OVERLAY_TERMS = (
    "overlay",
    "flood",
    "wetland",
    "wildfire",
    "interface",
    "wui",
    "fault",
    "geologic",
    "slope",
    "utility",
    "transport",
    "corridor",
)


@dataclass
class ArcGISDataset:
    category: str
    layer_name: str
    layer_url: str
    service_url: str
    features: list[dict]
    metadata: dict


def run_zoning_data_package(
    session,
    slugs: list[str],
    output_root: Path,
    max_depth: int = 1,
    crawl: bool = True,
    run_parse_extract: bool = True,
    http_client: Optional[HttpClient] = None,
) -> dict:
    output_root.mkdir(parents=True, exist_ok=True)
    summaries = []
    client = http_client or HttpClient()
    for slug in slugs:
        jurisdiction = session.scalar(select(Jurisdiction).where(Jurisdiction.slug == slug))
        if not jurisdiction:
            continue
        if crawl:
            crawl_jurisdiction(session, slug, max_depth=max_depth, http_client=client)
        if run_parse_extract:
            parse_jurisdiction(session, slug)
            extract_jurisdiction(session, slug)
        summary = export_jurisdiction_zoning_package(session, jurisdiction, output_root, http_client=client)
        summaries.append(summary)
    summary_path = output_root / "utah_zoning_dataset_summary.json"
    summary_path.write_text(json.dumps({"generated_at": datetime.utcnow().isoformat(), "municipalities": summaries}, indent=2), encoding="utf-8")
    return {"output_root": str(output_root), "summary_path": str(summary_path), "municipalities": summaries}


def export_jurisdiction_zoning_package(session, jurisdiction: Jurisdiction, output_root: Path, http_client: Optional[HttpClient] = None) -> dict:
    city_dir = output_root / slugify(jurisdiction.name)
    docs_dir = city_dir / "documents"
    city_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)
    client = http_client or HttpClient()

    arcgis_urls = discover_arcgis_urls_for_jurisdiction(session, jurisdiction.id)
    gis_datasets = fetch_arcgis_datasets(arcgis_urls, jurisdiction.name, client)
    zoning_fc = _combine_geojson([item for item in gis_datasets if item.category == "zoning"])
    parcel_fc = _combine_geojson([item for item in gis_datasets if item.category == "parcel"])
    overlays_fc = _combine_geojson([item for item in gis_datasets if item.category == "overlay"])
    (city_dir / "zoning_layers.geojson").write_text(json.dumps(zoning_fc, indent=2), encoding="utf-8")
    (city_dir / "parcel_layers.geojson").write_text(json.dumps(parcel_fc, indent=2), encoding="utf-8")
    (city_dir / "overlays.geojson").write_text(json.dumps(overlays_fc, indent=2), encoding="utf-8")

    zoning_code = build_zoning_code_json(session, jurisdiction.id)
    (city_dir / "zoning_code.json").write_text(json.dumps(zoning_code, indent=2), encoding="utf-8")

    documents = export_documents(session, jurisdiction.id, docs_dir)
    datasets = build_dataset_summary(jurisdiction, gis_datasets, documents, zoning_code)
    (city_dir / "datasets.json").write_text(json.dumps(datasets, indent=2), encoding="utf-8")
    return datasets


def discover_arcgis_urls_for_jurisdiction(session, jurisdiction_id: int) -> list[str]:
    urls: set[str] = set()
    storage = get_storage()
    sources = list(
        session.scalars(
            select(Source).where(
                Source.jurisdiction_id == jurisdiction_id,
                Source.active.is_(True),
            )
        )
    )
    for source in sources:
        if _is_arcgis_service_endpoint(source.source_url):
            urls.add(_normalize_arcgis_service_url(source.source_url))
        if (
            source.source_type in {"arcgis_hub", "arcgis_rest"}
            and source.source_url
            and ("arcgis.com" in source.source_url.lower() or _is_arcgis_service_endpoint(source.source_url))
        ):
            urls.add(_normalize_arcgis_service_url(source.source_url))
        for item in _extract_arcgis_item_ids(source.source_url):
            urls.add(item)
    for layer in session.scalars(select(MapLayer).where(MapLayer.jurisdiction_id == jurisdiction_id)):
        if layer.service_url and _is_arcgis_service_endpoint(layer.service_url):
            urls.add(_normalize_arcgis_service_url(layer.service_url))
    docs = list(session.scalars(select(Document).where(Document.jurisdiction_id == jurisdiction_id)))
    for doc in docs:
        blob = doc.text_blob_path
        if not blob:
            continue
        try:
            text = storage.read_bytes(blob).decode("utf-8", errors="ignore")
        except Exception:
            continue
        for match in ARCGIS_URL_RE.findall(text):
            urls.add(_normalize_arcgis_service_url(match))
        for item in _extract_arcgis_item_ids(text):
            urls.add(item)
    return sorted(urls)


def fetch_arcgis_datasets(service_urls: list[str], jurisdiction_name: str, http_client: HttpClient) -> list[ArcGISDataset]:
    service_urls = _expand_arcgis_portal_urls(service_urls, jurisdiction_name, http_client)
    for item in _search_arcgis_online_items(jurisdiction_name, http_client):
        item_url = item.get("url")
        if item_url and _is_arcgis_service_endpoint(item_url):
            service_urls.append(_normalize_arcgis_service_url(item_url))
        item_id = item.get("id")
        if item_id:
            for id_url in _resolve_arcgis_item_to_service_urls(f"https://www.arcgis.com/home/item.html?id={item_id}", http_client):
                if _is_arcgis_service_endpoint(id_url):
                    service_urls.append(_normalize_arcgis_service_url(id_url))
    service_urls = [url for url in service_urls if _is_arcgis_service_endpoint(url)]
    service_urls = sorted(set(service_urls))
    service_urls = service_urls[:12]
    datasets: list[ArcGISDataset] = []
    seen_layer_urls: set[str] = set()
    for service_url in service_urls:
        try:
            service_meta = _fetch_json(http_client, _json_url(service_url))
        except Exception:
            continue
        layers = service_meta.get("layers", [])
        service_type = (service_meta.get("type") or "").lower()
        if not layers and (
            re.search(r"/(?:MapServer|FeatureServer)/\d+$", service_url)
            or "feature layer" in service_type
            or "table" in service_type
        ):
            layer_urls = [service_url]
        else:
            layer_urls = [f"{service_url.rstrip('/')}/{layer.get('id')}" for layer in layers if layer.get("id") is not None]
        layer_urls = layer_urls[:8]
        for layer_url in layer_urls:
            if layer_url in seen_layer_urls:
                continue
            seen_layer_urls.add(layer_url)
            try:
                layer_meta = _fetch_json(http_client, _json_url(layer_url))
            except Exception:
                continue
            if not isinstance(layer_meta, dict):
                continue
            layer_name = layer_meta.get("name") or layer_url.rsplit("/", 1)[-1]
            category = classify_gis_layer(layer_name, layer_url)
            if category is None:
                continue
            features = _fetch_layer_features_geojson(http_client, layer_url)
            extent = layer_meta.get("extent") if isinstance(layer_meta.get("extent"), dict) else {}
            datasets.append(
                ArcGISDataset(
                    category=category,
                    layer_name=layer_name,
                    layer_url=layer_url,
                    service_url=service_url,
                    features=features,
                    metadata={
                        "layer_name": layer_name,
                        "feature_count": len(features),
                        "geometry_type": layer_meta.get("geometryType"),
                        "spatial_reference": extent.get("spatialReference") or layer_meta.get("sourceSpatialReference"),
                        "service_url": service_url,
                        "layer_url": layer_url,
                    },
                )
            )
    return datasets


def _expand_arcgis_portal_urls(service_urls: list[str], jurisdiction_name: str, http_client: HttpClient) -> list[str]:
    expanded = set(service_urls)
    for url in service_urls:
        for id_url in _resolve_arcgis_item_to_service_urls(url, http_client):
            if _is_arcgis_service_endpoint(id_url):
                expanded.add(_normalize_arcgis_service_url(id_url))
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        if not host.endswith("maps.arcgis.com"):
            continue
        portal = f"{parsed.scheme}://{parsed.netloc}"
        for item in _search_arcgis_portal_items(portal, jurisdiction_name, http_client):
            item_url = item.get("url")
            if item_url and _is_arcgis_service_endpoint(item_url):
                expanded.add(_normalize_arcgis_service_url(item_url))
            item_id = item.get("id")
            if item_id:
                for id_url in _resolve_arcgis_item_to_service_urls(f"{portal}/home/item.html?id={item_id}", http_client):
                    if _is_arcgis_service_endpoint(id_url):
                        expanded.add(_normalize_arcgis_service_url(id_url))
    return sorted(expanded)


def _search_arcgis_portal_items(portal: str, jurisdiction_name: str, http_client: HttpClient) -> list[dict]:
    org_id = None
    try:
        self_payload = _fetch_json(http_client, f"{portal}/sharing/rest/portals/self?f=json")
        org_id = self_payload.get("id")
    except Exception:
        org_id = None

    query_scopes = []
    if org_id:
        query_scopes.append(f"orgid:{org_id}")
    query_scopes.append(f'"{jurisdiction_name}"')
    query_scopes.append(jurisdiction_name)

    keywords = "(zoning OR parcel OR overlay OR flood OR wetland OR fault OR slope)"
    types = ["Feature Service", "Map Service", "Web Map"]
    results = []
    seen_ids = set()
    for scope in query_scopes:
        for item_type in types:
            q = f'{scope} AND {keywords} AND type:"{item_type}" AND access:public'
            params = urlencode(
                {
                    "f": "json",
                    "q": q,
                    "num": 20,
                    "sortField": "numViews",
                    "sortOrder": "desc",
                }
            )
            search_url = f"{portal}/sharing/rest/search?{params}"
            try:
                payload = _fetch_json(http_client, search_url)
            except Exception:
                continue
            for item in payload.get("results", []):
                item_id = item.get("id")
                if not item_id or item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
                results.append(item)
    # Fallback: query ArcGIS Online directly, which often indexes public municipal services
    global_results = _search_arcgis_online_items(jurisdiction_name, http_client)
    for item in global_results:
        item_id = item.get("id")
        if not item_id or item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        results.append(item)
    return results


def _search_arcgis_online_items(jurisdiction_name: str, http_client: HttpClient) -> list[dict]:
    types = ["Feature Service", "Map Service", "Web Map"]
    keywords = "(zoning OR parcel OR overlay OR flood OR wetland OR fault OR slope)"
    results = []
    seen_ids = set()
    for item_type in types:
        q = f'"{jurisdiction_name}" AND (Utah OR UT) AND {keywords} AND type:"{item_type}" AND access:public'
        params = urlencode(
            {
                "f": "json",
                "q": q,
                "num": 25,
                "sortField": "numViews",
                "sortOrder": "desc",
            }
        )
        url = f"https://www.arcgis.com/sharing/rest/search?{params}"
        try:
            payload = _fetch_json(http_client, url)
        except Exception:
            continue
        for item in payload.get("results", []):
            if not _item_matches_jurisdiction(item, jurisdiction_name):
                continue
            item_id = item.get("id")
            if not item_id or item_id in seen_ids:
                continue
            seen_ids.add(item_id)
            results.append(item)
    return results


def _item_matches_jurisdiction(item: dict, jurisdiction_name: str) -> bool:
    name_pattern = r"\b" + r"\s+".join(re.escape(part) for part in jurisdiction_name.lower().split()) + r"\b"
    tags = " ".join(item.get("tags") or [])
    text = " ".join(
        [
            str(item.get("title") or ""),
            str(item.get("snippet") or ""),
            str(item.get("description") or ""),
            tags,
            str(item.get("owner") or ""),
            str(item.get("url") or ""),
        ]
    ).lower()
    if not re.search(name_pattern, text):
        return False
    # Strong signal: explicit jurisdiction name plus land-use keyword in metadata.
    if any(keyword in text for keyword in ["zoning", "zone", "parcel", "land use", "overlay", "flood", "wetland", "fault", "slope"]):
        return True
    if "utah" in text or ".utah." in text or " ut " in text:
        return True
    # Allow local city GIS hosts even when metadata is sparse.
    url_text = str(item.get("url") or "").lower()
    return any(
        marker in url_text
        for marker in [
            "slc",
            "lehi",
            "draper",
            "herriman",
            "saratoga",
            "eaglemountain",
            "southjordan",
            "riverton",
            "heber",
            "sgcity",
        ]
    )


def _resolve_arcgis_item_to_service_urls(url_or_text: str, http_client: HttpClient) -> list[str]:
    item_ids = _extract_arcgis_item_ids(url_or_text)
    if not item_ids:
        return []
    parsed = urlparse(url_or_text)
    if parsed.netloc:
        portal = f"{parsed.scheme}://{parsed.netloc}"
    else:
        portal = "https://www.arcgis.com"
    urls: set[str] = set()
    for item_id in item_ids:
        item_url = f"{portal}/sharing/rest/content/items/{item_id}?f=json"
        try:
            item_payload = _fetch_json(http_client, item_url)
        except Exception:
            continue
        service_url = item_payload.get("url")
        if service_url and _is_arcgis_service_endpoint(service_url):
            urls.add(_normalize_arcgis_service_url(service_url))
        item_type = (item_payload.get("type") or "").lower()
        if "web map" in item_type:
            data_url = f"{portal}/sharing/rest/content/items/{item_id}/data?f=json"
            try:
                data_payload = _fetch_json(http_client, data_url)
            except Exception:
                continue
            for layer in data_payload.get("operationalLayers", []):
                layer_url = layer.get("url")
                if layer_url and _is_arcgis_service_endpoint(layer_url):
                    urls.add(_normalize_arcgis_service_url(layer_url))
                for sublayer in layer.get("layers", []):
                    sub_url = sublayer.get("url")
                    if sub_url and _is_arcgis_service_endpoint(sub_url):
                        urls.add(_normalize_arcgis_service_url(sub_url))
    return sorted(urls)


def _fetch_layer_features_geojson(http_client: HttpClient, layer_url: str) -> list[dict]:
    geojson_url = (
        f"{layer_url.rstrip('/')}/query?where=1%3D1&outFields=*&returnGeometry=true&outSR=4326&resultRecordCount=2000&f=geojson"
    )
    try:
        payload = _fetch_json(http_client, geojson_url)
        features = payload.get("features", [])
        if features:
            return features
    except Exception:
        pass
    fallback_url = (
        f"{layer_url.rstrip('/')}/query?where=1%3D1&outFields=*&returnGeometry=true&outSR=4326&resultRecordCount=2000&f=json"
    )
    payload = _fetch_json(http_client, fallback_url)
    features = []
    for feature in payload.get("features", []):
        geometry = _esri_geometry_to_geojson(feature.get("geometry") or {})
        properties = feature.get("attributes") or {}
        if geometry:
            features.append({"type": "Feature", "geometry": geometry, "properties": properties})
    return features


def _esri_geometry_to_geojson(geometry: dict) -> Optional[dict]:
    if "x" in geometry and "y" in geometry:
        return {"type": "Point", "coordinates": [geometry["x"], geometry["y"]]}
    if "paths" in geometry:
        if len(geometry["paths"]) == 1:
            return {"type": "LineString", "coordinates": geometry["paths"][0]}
        return {"type": "MultiLineString", "coordinates": geometry["paths"]}
    if "rings" in geometry:
        return {"type": "Polygon", "coordinates": geometry["rings"]}
    return None


def classify_gis_layer(name: str, url: str) -> Optional[str]:
    haystack = f"{name} {url}".lower()
    if any(term in haystack for term in ZONING_TERMS):
        return "zoning"
    if any(term in haystack for term in PARCEL_TERMS):
        return "parcel"
    if any(term in haystack for term in OVERLAY_TERMS):
        return "overlay"
    return None


def build_zoning_code_json(session, jurisdiction_id: int) -> dict:
    districts = [
        {"code": row.code, "name": row.name}
        for row in session.scalars(select(ZoningDistrict).where(ZoningDistrict.jurisdiction_id == jurisdiction_id))
    ]
    overlays = [
        {"code": row.code, "name": row.name}
        for row in session.scalars(select(ZoningOverlay).where(ZoningOverlay.jurisdiction_id == jurisdiction_id))
    ]
    standards = []
    for row in session.scalars(select(DevelopmentStandard).where(DevelopmentStandard.jurisdiction_id == jurisdiction_id)):
        standards.append(
            {
                "standard_type": row.standard_type,
                "value_numeric": row.value_numeric,
                "value_text": row.value_text,
                "unit": row.unit,
                "condition_text": row.condition_text,
                "source_document_id": row.source_document_id,
            }
        )
    facts = [
        {
            "field": row.normalized_field,
            "value_text": row.value_text,
            "value_numeric": row.value_numeric,
            "unit": row.unit,
            "source_url": _source_url_for_document(session, row.document_id),
            "last_updated": row.created_at.isoformat() if row.created_at else None,
        }
        for row in session.scalars(
            select(ExtractedFact).where(ExtractedFact.jurisdiction_id == jurisdiction_id, ExtractedFact.stale.is_(False))
        )
    ]
    return {"districts": districts, "overlays": overlays, "development_standards": standards, "facts": facts}


def export_documents(session, jurisdiction_id: int, docs_dir: Path) -> list[dict]:
    docs: list[dict] = []
    storage = get_storage()
    sources = list(
        session.scalars(
            select(Source).where(
                Source.jurisdiction_id == jurisdiction_id,
                Source.active.is_(True),
                Source.source_type.in_(
                    [
                        "zoning_map_pdf",
                        "future_land_use_pdf",
                        "municipal_code_pdf",
                        "municipal_code_html",
                        "planning_packet_pdf",
                        "application_packet_pdf",
                        "planning_homepage",
                    ]
                ),
            )
        )
    )
    for source in sources:
        artifact = session.scalar(
            select(Artifact).where(Artifact.source_id == source.id, Artifact.fetch_success.is_(True)).order_by(Artifact.fetched_at.desc())
        )
        if not artifact or not artifact.blob_path_raw:
            continue
        ext = _extension_for_artifact(artifact)
        if ext not in {"pdf", "html", "json"}:
            continue
        filename = f"{source.source_type}_{artifact.id}.{ext}"
        out_path = docs_dir / filename
        try:
            out_path.write_bytes(storage.read_bytes(artifact.blob_path_raw))
        except Exception:
            continue
        docs.append(
            {
                "type": "Document",
                "name": source.title or source.source_type,
                "format": ext.upper(),
                "source_url": source.source_url,
                "last_updated": artifact.fetched_at.isoformat() if artifact.fetched_at else None,
                "path": str(out_path),
            }
        )
    return docs


def build_dataset_summary(jurisdiction: Jurisdiction, gis_datasets: list[ArcGISDataset], documents: list[dict], zoning_code: dict) -> dict:
    datasets = []
    for item in gis_datasets:
        datasets.append(
            {
                "type": "GIS",
                "category": item.category,
                "name": item.layer_name,
                "format": "GeoJSON",
                "features": len(item.features),
                "source_url": item.layer_url,
                "last_updated": datetime.utcnow().isoformat(),
                "jurisdiction": jurisdiction.name,
            }
        )
    datasets.extend(documents)
    return {
        "city": jurisdiction.name,
        "jurisdiction": jurisdiction.name,
        "datasets": datasets,
        "counts": {
            "districts": len(zoning_code.get("districts", [])),
            "overlays": len(zoning_code.get("overlays", [])),
            "development_standards": len(zoning_code.get("development_standards", [])),
            "gis_layers": len(gis_datasets),
            "documents": len(documents),
        },
    }


def default_utah_municipality_slugs(session, limit: int = 10) -> list[str]:
    priority = [seed.slug for seed in PRIORITY_UTAH_JURISDICTIONS if seed.type == "city"]
    rows = []
    for slug in priority:
        exists = session.scalar(select(Jurisdiction.id).where(Jurisdiction.slug == slug))
        if exists:
            rows.append(slug)
        if len(rows) >= limit:
            return rows
    if len(rows) < limit:
        fallback = list(
            session.scalars(
                select(Jurisdiction.slug)
                .where(Jurisdiction.state_code == "UT", Jurisdiction.type.in_(["city", "town"]))
                .order_by(Jurisdiction.name)
                .limit(limit * 3)
            )
        )
        for slug in fallback:
            if slug in rows:
                continue
            rows.append(slug)
            if len(rows) >= limit:
                break
    return rows


def _combine_geojson(datasets: Iterable[ArcGISDataset]) -> dict:
    features = []
    metadata = []
    for item in datasets:
        metadata.append(item.metadata)
        for feature in item.features:
            props = dict(feature.get("properties") or {})
            props["_layer_name"] = item.layer_name
            props["_layer_url"] = item.layer_url
            features.append({"type": "Feature", "geometry": feature.get("geometry"), "properties": props})
    return {"type": "FeatureCollection", "features": features, "metadata": metadata}


def _fetch_json(http_client: HttpClient, url: str) -> dict:
    response = http_client.get(url)
    return json.loads(response.content.decode("utf-8", errors="ignore"))


def _json_url(url: str) -> str:
    parsed = urlparse(url)
    base = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    if "f=json" in (parsed.query or "").lower():
        return url
    return f"{base}?f=json"


def _looks_like_arcgis_url(url: str) -> bool:
    url = (url or "").lower()
    if "arcgis" not in url and "featureserver" not in url and "mapserver" not in url:
        return False
    return any(term in url for term in ("mapserver", "featureserver", "arcgis/rest/services", "server/rest/services"))


def _is_arcgis_service_endpoint(url: str) -> bool:
    if not url:
        return False
    lowered = url.lower()
    if "/query?" in lowered:
        return False
    return bool(
        re.search(r"/(?:arcgis|server)/(?:rest/)?services/.+/(?:mapserver|featureserver)(?:/\d+)?(?:$|\?)", lowered)
        or re.search(r"/(?:mapserver|featureserver)(?:/\d+)?(?:$|\?)", lowered)
    )


def _extract_arcgis_item_ids(text: str) -> list[str]:
    if not text:
        return []
    ids = [match.group(1).lower() for match in ARCGIS_ITEM_ID_RE.finditer(text)]
    try:
        parsed = urlparse(text)
        if parsed.query:
            query = parse_qs(parsed.query)
            for value in query.get("id", []):
                if re.fullmatch(r"[a-fA-F0-9]{32}", value):
                    ids.append(value.lower())
    except Exception:
        pass
    deduped = []
    seen = set()
    for item_id in ids:
        if item_id in seen:
            continue
        seen.add(item_id)
        deduped.append(item_id)
    return deduped


def _normalize_arcgis_service_url(url: str) -> str:
    clean = url.split("?")[0].rstrip("/")
    if clean.lower().endswith("/rest"):
        clean = clean + "/services"
    return clean


def _extension_for_artifact(artifact: Artifact) -> str:
    content_type = (artifact.content_type or "").lower()
    if "pdf" in content_type or artifact.blob_path_raw.endswith(".pdf"):
        return "pdf"
    if "json" in content_type or artifact.blob_path_raw.endswith(".json"):
        return "json"
    return "html"


def _source_url_for_document(session, document_id: Optional[int]) -> Optional[str]:
    if not document_id:
        return None
    document = session.get(Document, document_id)
    if not document:
        return None
    source = session.get(Source, document.artifact.source_id)
    return source.source_url if source else None
