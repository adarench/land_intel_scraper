from __future__ import annotations

import hashlib
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode, urlparse

import httpx
from sqlalchemy import select

from zoning.config.settings import get_settings
from zoning.models import Artifact, Jurisdiction, Source
from zoning.storage.factory import get_storage
from zoning.utils.http import HttpClient
from zoning.utils.slug import slugify


ZONING_KEYWORDS = [
    "zoning",
    "zone",
    "landuse",
    "land_use",
    "land use",
    "future land use",
    "future_land_use",
    "district",
    "overlay",
    "planning",
    "development",
    "parcel zoning",
    "zoning district",
    "zone district",
]
OVERLAY_KEYWORDS = ["overlay", "flood", "wetland", "fault", "slope", "wildfire", "wui"]
PARCEL_KEYWORDS = ["parcel", "apn", "taxlot", "tax lot", "cadastre"]
LAYER_PROP_CODE_KEYS = ["zoning_code", "zone_code", "zone", "zoning", "district", "code"]
LAYER_PROP_NAME_KEYS = ["zoning_name", "zone_name", "district_name", "land_use", "landuse", "zone_desc", "description"]
LAYER_PROP_DENSITY_KEYS = ["density", "duac", "du_per_acre", "units_per_acre", "max_density"]
LAYER_PROP_OVERLAY_KEYS = ["overlay", "overlay_name", "special", "restriction"]
CITY_FIELD_HINTS = ["city", "municipality", "jurisdiction", "commune", "name"]
COUNTY_PORTAL_HINTS = {
    "salt lake": [
        "https://maps.slco.org",
        "https://slco.maps.arcgis.com",
    ],
    "utah": [
        "https://maps.utahcounty.gov",
        "https://utahcounty.maps.arcgis.com",
    ],
    "wasatch": [
        "https://maps.wasatch.utah.gov",
        "https://wasatchcounty.maps.arcgis.com",
    ],
    "washington": [
        "https://gis.washco.utah.gov",
        "https://washco.maps.arcgis.com",
    ],
}
LLM_LAYER_SCORER_SYSTEM_PROMPT = """You classify municipal GIS layers for land-development zoning analysis.
Return strict JSON with key 'classifications' (array). Each item must include:
- source_layer (string)
- label (one of: core_zoning, overlay_regulatory, parcel, likely_noise, uncertain)
- confidence (number 0 to 1)
- reason (short string)
Use only the provided layer manifest data."""


@dataclass(frozen=True)
class CityTarget:
    slug: str
    name: str
    county_name: str
    official_website_url: str


class ArcGISDiscoveryClient:
    def __init__(self, cache_dir: Path, timeout_client: Optional[HttpClient] = None):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.client = timeout_client
        self._direct_client = httpx.Client(
            timeout=12.0,
            headers={"User-Agent": "UtahZoningGISHarvester/0.2"},
            follow_redirects=True,
        )

    def get_json(self, url: str, use_cache: bool = True) -> Optional[dict[str, Any]]:
        cache_key = hashlib.sha256(url.encode("utf-8")).hexdigest()
        cache_path = self.cache_dir / f"{cache_key}.json"
        if use_cache and cache_path.exists():
            try:
                return json.loads(cache_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        try:
            response = self.client.get(url) if self.client is not None else self._direct_client.get(url)
            payload = json.loads(response.content.decode("utf-8", errors="ignore"))
        except Exception:
            return None
        if use_cache:
            try:
                cache_path.write_text(json.dumps(payload), encoding="utf-8")
            except Exception:
                pass
        return payload if isinstance(payload, dict) else None


def run_gis_first_harvest(
    session,
    output_root: Path,
    max_cities: Optional[int] = None,
    city_slugs: Optional[list[str]] = None,
    max_workers: int = 6,
    llm_scoring: bool = True,
) -> dict[str, Any]:
    output_root.mkdir(parents=True, exist_ok=True)
    cache_dir = output_root / "_cache" / "arcgis_search"
    cities = _select_city_targets(session, max_cities=max_cities, city_slugs=city_slugs)
    doc_source_map = _build_city_document_sources(session, [city.slug for city in cities])
    results: list[dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {
            pool.submit(
                _process_city,
                city=city,
                output_root=output_root,
                cache_dir=cache_dir,
                documents=doc_source_map.get(city.slug, []),
                llm_scoring=llm_scoring,
            ): city.slug
            for city in cities
        }
        for future in as_completed(futures):
            slug = futures[future]
            try:
                results.append(future.result())
            except Exception as exc:
                results.append(
                    {
                        "city_slug": slug,
                        "city": slug.replace("-", " ").title(),
                        "zoning_layers_found": 0,
                        "overlay_layers_found": 0,
                        "feature_count": 0,
                        "error": str(exc),
                    }
                )

    results.sort(key=lambda row: row["city"])
    summary = {
        "cities_processed": len(results),
        "cities_with_zoning_layers": sum(1 for row in results if row["zoning_layers_found"] > 0),
        "total_zoning_layers": sum(row["zoning_layers_found"] for row in results),
        "total_overlay_layers": sum(row["overlay_layers_found"] for row in results),
        "total_features": sum(row["feature_count"] for row in results),
        "coverage_percent_zoning_layers": (
            round(100.0 * sum(1 for row in results if row["zoning_layers_found"] > 0) / len(results), 1)
            if results
            else 0.0
        ),
        "rows": results,
    }
    summary_path = output_root / "coverage_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return {"output_root": str(output_root), "summary_path": str(summary_path), "summary": summary}


def _process_city(
    city: CityTarget,
    output_root: Path,
    cache_dir: Path,
    documents: list[dict[str, Any]],
    llm_scoring: bool,
) -> dict[str, Any]:
    arcgis = ArcGISDiscoveryClient(cache_dir=cache_dir)
    city_dir = output_root / slugify(city.name)
    docs_dir = city_dir / "documents"
    raw_dir = city_dir / "raw_layers"
    llm_scored_dir = city_dir / "llm_scored"
    query_ready_dir = city_dir / "zoning_query_ready"
    city_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)
    llm_scored_dir.mkdir(parents=True, exist_ok=True)
    query_ready_dir.mkdir(parents=True, exist_ok=True)

    city_boundary_bbox = _discover_city_boundary_bbox(arcgis, city)
    candidate_items = _discover_candidate_items(arcgis, city)
    layer_urls = _expand_item_layer_urls(arcgis, candidate_items)
    validated_layers = []
    for layer_url in layer_urls:
        layer = _fetch_layer_geojson(arcgis, layer_url)
        if not layer:
            continue
        if not _is_zoning_related_layer(layer):
            continue
        if not _validate_layer_for_city(layer, city, city_boundary_bbox):
            continue
        validated_layers.append(layer)

    manifests = [_build_layer_manifest(city, layer) for layer in validated_layers]
    (raw_dir / "layer_manifest.json").write_text(json.dumps(manifests, indent=2), encoding="utf-8")
    (raw_dir / "all_layers.geojson").write_text(
        json.dumps(_merge_layer_feature_collections(validated_layers), indent=2), encoding="utf-8"
    )

    llm_scored = _score_layer_manifests_with_llm(city, manifests) if llm_scoring else _heuristic_manifest_scores(manifests)
    (llm_scored_dir / "layer_manifest_scored.json").write_text(json.dumps(llm_scored, indent=2), encoding="utf-8")
    scored_by_url = {row.get("source_layer"): row for row in llm_scored}

    core_layers = [layer for layer in validated_layers if scored_by_url.get(layer["source_layer"], {}).get("label") == "core_zoning"]
    overlay_query_layers = [
        layer for layer in validated_layers if scored_by_url.get(layer["source_layer"], {}).get("label") == "overlay_regulatory"
    ]
    parcel_query_layers = [layer for layer in validated_layers if scored_by_url.get(layer["source_layer"], {}).get("label") == "parcel"]
    uncertain_layers = [
        layer for layer in validated_layers if scored_by_url.get(layer["source_layer"], {}).get("label") in {"uncertain", "likely_noise"}
    ]

    (query_ready_dir / "core_zoning.geojson").write_text(
        json.dumps(_merge_layer_feature_collections(core_layers), indent=2), encoding="utf-8"
    )
    (query_ready_dir / "overlay_regulatory.geojson").write_text(
        json.dumps(_merge_layer_feature_collections(overlay_query_layers), indent=2), encoding="utf-8"
    )
    (query_ready_dir / "parcel.geojson").write_text(
        json.dumps(_merge_layer_feature_collections(parcel_query_layers), indent=2), encoding="utf-8"
    )
    (query_ready_dir / "uncertain_or_noise.geojson").write_text(
        json.dumps(_merge_layer_feature_collections(uncertain_layers), indent=2), encoding="utf-8"
    )

    # Preserve existing top-level files while biasing towards LLM triage outputs.
    zoning_layers = core_layers or [layer for layer in validated_layers if layer["category"] == "zoning"]
    overlay_layers = overlay_query_layers or [layer for layer in validated_layers if layer["category"] == "overlay"]
    parcel_layers = parcel_query_layers or [layer for layer in validated_layers if layer["category"] == "parcel"]

    zoning_fc = _merge_layer_feature_collections(zoning_layers)
    overlay_fc = _merge_layer_feature_collections(overlay_layers)
    parcel_fc = _merge_layer_feature_collections(parcel_layers)
    (city_dir / "zoning_layers.geojson").write_text(json.dumps(zoning_fc, indent=2), encoding="utf-8")
    (city_dir / "overlay_layers.geojson").write_text(json.dumps(overlay_fc, indent=2), encoding="utf-8")
    (city_dir / "parcel_layers.geojson").write_text(json.dumps(parcel_fc, indent=2), encoding="utf-8")

    normalized_rows = _normalize_zoning_records(city, zoning_layers + overlay_layers + parcel_layers)
    (city_dir / "normalized_zoning.json").write_text(json.dumps(normalized_rows, indent=2), encoding="utf-8")

    copied_docs = _copy_documents_with_text_extract(documents, docs_dir)
    metadata = {
        "city": city.name,
        "city_slug": city.slug,
        "county_name": city.county_name,
        "zoning_layers_found": len(zoning_layers),
        "overlay_layers_found": len(overlay_layers),
        "parcel_layers_found": len(parcel_layers),
        "validated_layer_count": len(validated_layers),
        "feature_count": sum(layer["feature_count"] for layer in validated_layers),
        "llm_triage_counts": _count_labels(llm_scored),
        "layer_sources": [
            {
                "name": layer["layer_name"],
                "category": layer["category"],
                "source_layer": layer["source_layer"],
                "feature_count": layer["feature_count"],
                "crs": layer.get("crs"),
            }
            for layer in validated_layers
        ],
        "documents": copied_docs,
    }
    (city_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return {
        "city_slug": city.slug,
        "city": city.name,
        "zoning_layers_found": len(zoning_layers),
        "overlay_layers_found": len(overlay_layers),
        "feature_count": metadata["feature_count"],
    }


def _select_city_targets(session, max_cities: Optional[int], city_slugs: Optional[list[str]]) -> list[CityTarget]:
    stmt = select(Jurisdiction).where(Jurisdiction.state_code == "UT", Jurisdiction.type.in_(["city", "town"]))
    if city_slugs:
        stmt = stmt.where(Jurisdiction.slug.in_(city_slugs))
    rows = list(session.scalars(stmt.order_by(Jurisdiction.name)))
    if max_cities:
        rows = rows[:max_cities]
    return [
        CityTarget(
            slug=row.slug,
            name=row.name,
            county_name=row.county_name or "",
            official_website_url=row.official_website_url or "",
        )
        for row in rows
    ]


def _build_city_document_sources(session, city_slugs: list[str]) -> dict[str, list[dict[str, Any]]]:
    if not city_slugs:
        return {}
    storage = get_storage()
    out: dict[str, list[dict[str, Any]]] = {}
    jurisdictions = list(session.scalars(select(Jurisdiction).where(Jurisdiction.slug.in_(city_slugs))))
    for jurisdiction in jurisdictions:
        docs = []
        sources = list(
            session.scalars(
                select(Source).where(
                    Source.jurisdiction_id == jurisdiction.id,
                    Source.source_type.in_(
                        [
                            "zoning_map_pdf",
                            "future_land_use_pdf",
                            "municipal_code_pdf",
                            "municipal_code_html",
                            "planning_packet_pdf",
                            "planning_homepage",
                        ]
                    ),
                )
            )
        )
        for source in sources:
            artifact = session.scalar(
                select(Artifact)
                .where(Artifact.source_id == source.id, Artifact.fetch_success.is_(True))
                .order_by(Artifact.fetched_at.desc())
            )
            if not artifact or not artifact.blob_path_raw:
                continue
            docs.append(
                {
                    "source_type": source.source_type,
                    "source_url": source.source_url,
                    "title": source.title or source.source_type,
                    "fetched_at": artifact.fetched_at.isoformat() if artifact.fetched_at else None,
                    "blob_path_raw": artifact.blob_path_raw,
                    "content_type": artifact.content_type or "",
                    "storage_backend": storage.__class__.__name__,
                }
            )
        out[jurisdiction.slug] = docs
    return out


def _discover_candidate_items(arcgis: ArcGISDiscoveryClient, city: CityTarget) -> list[dict[str, Any]]:
    name_variants = _city_name_variants(city)
    queries = [
        f'zoning "{city.name}"',
        f'"{city.name}" zoning',
        f'"{city.name}" land use',
        f'"{city.name}" zoning districts',
        f'"{city.name}" parcel zoning',
    ]
    for variant in name_variants:
        queries.extend(
            [
                f'"{variant}" zoning',
                f'"{variant}" land use',
                f'"{variant}" planning district',
            ]
        )
    if city.county_name:
        queries.extend(
            [
                f'"{city.county_name} County" "{city.name}" zoning',
                f'"{city.county_name} County" "{city.name}" land use',
                f'"{city.county_name} County" zoning districts',
            ]
        )
    item_types = ["Feature Service", "Map Service", "Web Map", "Feature Layer"]
    candidates = {}
    for query in queries:
        for item_type in item_types:
            params = urlencode(
                {
                    "f": "json",
                    "q": f'{query} AND (Utah OR UT) AND type:"{item_type}" AND access:public',
                    "num": 80,
                    "sortField": "numViews",
                    "sortOrder": "desc",
                }
            )
            payload = arcgis.get_json(f"https://www.arcgis.com/sharing/rest/search?{params}")
            if not payload:
                continue
            for item in payload.get("results", [])[:40]:
                item_id = item.get("id")
                if not item_id:
                    continue
                candidates[item_id] = item

    for portal in _portal_candidates_for_city(city):
        for item in _discover_items_from_portal(arcgis, portal, city)[:80]:
            item_id = item.get("id") or hashlib.sha256(str(item).encode("utf-8")).hexdigest()
            candidates[item_id] = item
    for item in _discover_county_fallback_items(arcgis, city)[:120]:
        item_id = item.get("id") or hashlib.sha256(str(item).encode("utf-8")).hexdigest()
        candidates[item_id] = item
    return list(candidates.values())[:150]


def _portal_candidates_for_city(city: CityTarget) -> list[str]:
    city_slug = city.slug
    slug_compact = city_slug.replace("-", "")
    token_compact = "".join(ch for ch in city.name.lower() if ch.isalnum())
    token_dash = "-".join(city.name.lower().split())
    token_dot = ".".join(city.name.lower().split())
    candidates = [
        f"https://gis.{slug_compact}.org",
        f"https://maps.{slug_compact}.org",
        f"https://data.{slug_compact}.org",
        f"https://{slug_compact}.maps.arcgis.com",
        f"https://{slug_compact}.arcgis.com",
        f"https://gis.{token_dash}.org",
        f"https://maps.{token_dash}.org",
        f"https://data.{token_dash}.org",
        f"https://gis.{token_dot}.org",
        f"https://maps.{token_dot}.org",
        f"https://data.{token_dot}.org",
        f"https://{token_compact}.maps.arcgis.com",
        f"https://{token_compact}.arcgis.com",
    ]
    if city.official_website_url:
        parsed = urlparse(city.official_website_url)
        host = parsed.netloc
        if host:
            candidates.extend([f"https://gis.{host}", f"https://maps.{host}", f"https://data.{host}"])
            host_parts = [part for part in host.split(".") if part and part not in {"www", "gov", "org", "com", "utah"}]
            for part in host_parts:
                candidates.extend([f"https://{part}.maps.arcgis.com", f"https://{part}.arcgis.com"])
    county_key = (city.county_name or "").strip().lower()
    candidates.extend(COUNTY_PORTAL_HINTS.get(county_key, []))
    return sorted(set(candidates))


def _city_name_variants(city: CityTarget) -> set[str]:
    variants = {city.name}
    compact = "".join(ch for ch in city.name if ch.isalnum() or ch.isspace()).strip()
    variants.add(compact)
    variants.add(compact.replace(" ", ""))
    variants.add(compact.replace(" ", "-"))
    if " city" in compact.lower():
        variants.add(compact.lower().replace(" city", "").strip())
    if "st." in compact.lower():
        variants.add(compact.lower().replace("st.", "saint"))
    if "saint" in compact.lower():
        variants.add(compact.lower().replace("saint", "st").strip())
    return {variant.strip() for variant in variants if variant and variant.strip()}


def _discover_county_fallback_items(arcgis: ArcGISDiscoveryClient, city: CityTarget) -> list[dict[str, Any]]:
    if not city.county_name:
        return []
    county_key = city.county_name.strip().lower()
    out: list[dict[str, Any]] = []
    query_terms = [
        f'"{city.county_name} County" zoning',
        f'"{city.county_name} County" land use',
        f'"{city.county_name} County" parcels',
        f'"{city.name}" "{city.county_name} County" zoning',
    ]
    item_types = ["Feature Service", "Map Service", "Web Map", "Feature Layer"]
    for query in query_terms:
        for item_type in item_types:
            params = urlencode(
                {
                    "f": "json",
                    "q": f'{query} AND (Utah OR UT) AND type:"{item_type}" AND access:public',
                    "num": 50,
                    "sortField": "numViews",
                    "sortOrder": "desc",
                }
            )
            payload = arcgis.get_json(f"https://www.arcgis.com/sharing/rest/search?{params}")
            if not payload:
                continue
            out.extend(payload.get("results", [])[:30])
    for portal in COUNTY_PORTAL_HINTS.get(county_key, []):
        out.extend(_discover_items_from_portal(arcgis, portal, city))
    return out


def _discover_items_from_portal(arcgis: ArcGISDiscoveryClient, portal: str, city: CityTarget) -> list[dict[str, Any]]:
    out = []
    item_types = ["Feature Service", "Map Service", "Web Map", "Feature Layer"]
    for item_type in item_types:
        params = urlencode(
            {
                "f": "json",
                "q": f'"{city.name}" AND (zoning OR land use OR parcel OR overlay) AND type:"{item_type}" AND access:public',
                "num": 30,
                "sortField": "numViews",
                "sortOrder": "desc",
            }
        )
        payload = arcgis.get_json(f"{portal}/sharing/rest/search?{params}")
        if payload:
            out.extend(payload.get("results", []))
    for rest_root in [f"{portal}/arcgis/rest/services", f"{portal}/server/rest/services"]:
        out.extend(_discover_services_from_rest_root(arcgis, rest_root))
    return out


def _discover_services_from_rest_root(arcgis: ArcGISDiscoveryClient, rest_root: str) -> list[dict[str, Any]]:
    discovered: list[dict[str, Any]] = []
    root_json = arcgis.get_json(f"{rest_root}?f=json")
    if not root_json:
        return discovered

    def _collect_from_payload(payload: dict[str, Any], folder: str = "") -> None:
        services = payload.get("services", [])
        for svc in services:
            name = svc.get("name", "")
            typ = svc.get("type", "")
            if typ not in {"MapServer", "FeatureServer"}:
                continue
            if folder and not name.lower().startswith(folder.lower() + "/"):
                name = f"{folder}/{name}"
            url = f"{rest_root}/{name}/{typ}"
            discovered.append({"id": hashlib.sha256(url.encode()).hexdigest(), "title": name, "type": typ, "url": url})

    _collect_from_payload(root_json)
    for folder in root_json.get("folders", []):
        folder_json = arcgis.get_json(f"{rest_root}/{folder}?f=json")
        if not folder_json:
            continue
        _collect_from_payload(folder_json, folder=folder)
    return discovered


def _expand_item_layer_urls(arcgis: ArcGISDiscoveryClient, items: list[dict[str, Any]]) -> list[str]:
    layer_urls = set()
    for item in items:
        if len(layer_urls) >= 80:
            break
        item_type = (item.get("type") or "").lower()
        item_url = item.get("url")
        item_id = item.get("id")
        if item_url and _is_service_or_layer_url(item_url):
            layer_urls.update(_enumerate_layer_urls_from_service(arcgis, item_url))
        if item_url and "/sharing/rest/content/items/" in item_url and item_id:
            layer_urls.update(_extract_layer_urls_from_webmap(arcgis, item_id))
        if "web map" in item_type and item_id:
            layer_urls.update(_extract_layer_urls_from_webmap(arcgis, item_id))
    return sorted(layer_urls)[:80]


def _enumerate_layer_urls_from_service(arcgis: ArcGISDiscoveryClient, url: str) -> set[str]:
    url = _normalize_service_url(url)
    out = set()
    if re.search(r"/(MapServer|FeatureServer)/\d+$", url, re.I):
        out.add(url)
        return out
    payload = arcgis.get_json(_json_url(url))
    if not payload:
        return out
    layers = list(payload.get("layers", [])) + list(payload.get("tables", []))
    if not layers and payload.get("type", "").lower().endswith("layer"):
        out.add(url)
        return out
    for layer in layers:
        layer_id = layer.get("id")
        if layer_id is None:
            continue
        out.add(f"{url}/{layer_id}")
    return out


def _extract_layer_urls_from_webmap(arcgis: ArcGISDiscoveryClient, item_id: str) -> set[str]:
    out = set()
    candidates = [
        f"https://www.arcgis.com/sharing/rest/content/items/{item_id}/data?f=json",
        f"https://www.arcgis.com/sharing/rest/content/items/{item_id}?f=json",
    ]
    for candidate in candidates:
        data = arcgis.get_json(candidate)
        if not data:
            continue
        for layer in data.get("operationalLayers", []):
            url = layer.get("url")
            if url and _is_service_or_layer_url(url):
                out.update(_enumerate_layer_urls_from_service(arcgis, url))
            for sub in layer.get("layers", []):
                sub_url = sub.get("url")
                if sub_url and _is_service_or_layer_url(sub_url):
                    out.update(_enumerate_layer_urls_from_service(arcgis, sub_url))
        for layer in data.get("tables", []):
            table_url = layer.get("url")
            if table_url and _is_service_or_layer_url(table_url):
                out.update(_enumerate_layer_urls_from_service(arcgis, table_url))
        basemap = data.get("baseMap") or {}
        for layer in basemap.get("baseMapLayers", []):
            base_url = layer.get("url")
            if base_url and _is_service_or_layer_url(base_url):
                out.update(_enumerate_layer_urls_from_service(arcgis, base_url))
    return out


def _discover_city_boundary_bbox(arcgis: ArcGISDiscoveryClient, city: CityTarget) -> Optional[tuple[float, float, float, float]]:
    boundary_queries = [
        f'"{city.name}" Utah city boundary type:"Feature Service" AND access:public',
        f'"{city.name}" city limits Utah type:"Feature Service" AND access:public',
        f'"{city.name}" municipal boundary Utah type:"Feature Service" AND access:public',
    ]
    for query in boundary_queries:
        params = urlencode(
            {
                "f": "json",
                "q": query,
                "num": 15,
                "sortField": "numViews",
                "sortOrder": "desc",
            }
        )
        payload = arcgis.get_json(f"https://www.arcgis.com/sharing/rest/search?{params}")
        if not payload:
            continue
        for item in payload.get("results", []):
            url = item.get("url")
            if not url:
                continue
            layer_urls = _enumerate_layer_urls_from_service(arcgis, url)
            for layer_url in layer_urls:
                layer = _fetch_layer_geojson(arcgis, layer_url, result_count=800)
                if not layer:
                    continue
                bbox = _city_bbox_from_boundary_layer(city, layer)
                if bbox:
                    return bbox
    return _geocode_city_bbox(arcgis, city)


def _city_bbox_from_boundary_layer(city: CityTarget, layer: dict[str, Any]) -> Optional[tuple[float, float, float, float]]:
    city_name = city.name.lower()
    for feat in layer.get("features", []):
        props = feat.get("properties") or {}
        for field_name in CITY_FIELD_HINTS:
            for key, value in props.items():
                if field_name in str(key).lower() and city_name in str(value).lower():
                    geom = feat.get("geometry") or {}
                    bbox = _compute_bbox([{"geometry": geom}])
                    if bbox:
                        return bbox
    return layer.get("bbox")


def _geocode_city_bbox(arcgis: ArcGISDiscoveryClient, city: CityTarget) -> Optional[tuple[float, float, float, float]]:
    params = urlencode(
        {
            "f": "json",
            "SingleLine": f"{city.name}, Utah",
            "outFields": "*",
            "maxLocations": 1,
        }
    )
    payload = arcgis.get_json(
        f"https://geocode.arcgis.com/arcgis/rest/services/World/GeocodeServer/findAddressCandidates?{params}",
        use_cache=False,
    )
    if not payload:
        return None
    candidates = payload.get("candidates") or []
    if not candidates:
        return None
    top = candidates[0]
    extent = top.get("extent")
    if isinstance(extent, dict):
        xmin = extent.get("xmin")
        ymin = extent.get("ymin")
        xmax = extent.get("xmax")
        ymax = extent.get("ymax")
        if all(isinstance(v, (int, float)) for v in [xmin, ymin, xmax, ymax]):
            return (float(xmin), float(ymin), float(xmax), float(ymax))
    location = top.get("location") or {}
    x = location.get("x")
    y = location.get("y")
    if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
        return None
    padding = 0.12
    return (float(x) - padding, float(y) - padding, float(x) + padding, float(y) + padding)


def _fetch_layer_geojson(arcgis: ArcGISDiscoveryClient, layer_url: str, result_count: int = 120) -> Optional[dict[str, Any]]:
    layer_meta = arcgis.get_json(_json_url(layer_url))
    if not layer_meta:
        return None
    layer_name = layer_meta.get("name") or layer_url.rsplit("/", 1)[-1]
    fields = layer_meta.get("fields") or []
    q_geojson = (
        f"{layer_url}/query?where=1%3D1&outFields=*&returnGeometry=true&outSR=4326&geometryPrecision=6&"
        f"resultRecordCount={result_count}&f=geojson"
    )
    payload = arcgis.get_json(q_geojson)
    features = []
    crs = None
    if payload and payload.get("type") == "FeatureCollection":
        features = payload.get("features", [])
        crs = payload.get("crs")
    if not features:
        fallback = arcgis.get_json(
            f"{layer_url}/query?where=1%3D1&outFields=*&returnGeometry=true&outSR=4326&geometryPrecision=6&"
            f"resultRecordCount={result_count}&f=json"
        )
        if not fallback:
            return None
        for feat in fallback.get("features", []):
            geom = _esri_to_geojson_geometry(feat.get("geometry") or {})
            if not geom:
                continue
            features.append({"type": "Feature", "geometry": geom, "properties": feat.get("attributes") or {}})
        crs = fallback.get("spatialReference")
    bbox = _compute_bbox(features)
    return {
        "source_layer": layer_url,
        "layer_name": layer_name,
        "fields": fields,
        "features": features,
        "feature_count": len(features),
        "bbox": bbox,
        "crs": crs,
        "category": _classify_layer_category(layer_name, fields),
        "metadata_owner": layer_meta.get("serviceItemId") or layer_meta.get("copyrightText") or layer_meta.get("name"),
        "layer_meta": layer_meta,
    }


def _is_zoning_related_layer(layer: dict[str, Any]) -> bool:
    haystack = " ".join(
        [
            str(layer.get("layer_name", "")),
            " ".join(str(field.get("name", "")) for field in layer.get("fields", [])),
            " ".join(str(field.get("alias", "")) for field in layer.get("fields", [])),
            json.dumps(layer.get("layer_meta", {}), default=str),
        ]
    ).lower()
    if any(_fuzzy_contains(haystack, keyword) for keyword in ZONING_KEYWORDS):
        return True
    return bool(re.search(r"\b(zone|zoning|land[\s_]*use|future[\s_]*land[\s_]*use|district)\b", haystack))


def _validate_layer_for_city(
    layer: dict[str, Any], city: CityTarget, city_boundary_bbox: Optional[tuple[float, float, float, float]]
) -> bool:
    city_name = city.name.lower()
    city_pattern = r"\b" + r"\s+".join(re.escape(part) for part in city_name.split()) + r"\b"
    county_name = getattr(city, "county_name", "") or ""
    county_pattern = r"\b" + re.escape(county_name.lower()) + r"\b" if county_name else None
    layer_text = json.dumps(layer.get("layer_meta", {}), default=str).lower() + " " + layer.get("layer_name", "").lower()
    metadata_city_match = bool(re.search(city_pattern, layer_text))
    metadata_county_match = bool(county_pattern and re.search(county_pattern, layer_text))

    attr_city_match = False
    attr_county_match = False
    for feat in layer.get("features", [])[:80]:
        props = feat.get("properties") or {}
        blob = " ".join(str(v) for v in props.values()).lower()
        if re.search(city_pattern, blob):
            attr_city_match = True
            break
        if county_pattern and re.search(county_pattern, blob):
            attr_county_match = True

    spatial_match = False
    if city_boundary_bbox and layer.get("bbox"):
        spatial_match = _bbox_intersects(city_boundary_bbox, layer["bbox"])

    score = int(metadata_city_match) + int(attr_city_match) + int(spatial_match)
    if score >= 1:
        return True
    # Accept county-level zoning layers when city boundary is unknown and county signals are strong.
    return bool((not city_boundary_bbox) and (metadata_county_match or attr_county_match))


def _classify_layer_category(layer_name: str, fields: list[dict[str, Any]]) -> str:
    haystack = (layer_name + " " + " ".join(str(field.get("name", "")) for field in fields)).lower()
    has_zoning = any(
        _fuzzy_contains(haystack, key)
        for key in ["zoning", "land use", "land_use", "district", "future land use", "zoning district", "zone district"]
    ) or bool(re.search(r"\bzoning\b", haystack))
    has_overlay = any(_fuzzy_contains(haystack, key) for key in OVERLAY_KEYWORDS)
    has_parcel = any(_fuzzy_contains(haystack, key) for key in PARCEL_KEYWORDS)
    if has_zoning:
        return "zoning"
    if has_overlay:
        return "overlay"
    if has_parcel:
        return "parcel"
    return "zoning"


def _merge_layer_feature_collections(layers: list[dict[str, Any]]) -> dict[str, Any]:
    features = []
    for layer in layers:
        for feat in layer.get("features", []):
            props = dict(feat.get("properties") or {})
            props["_source_layer"] = layer.get("source_layer")
            props["_layer_name"] = layer.get("layer_name")
            features.append({"type": "Feature", "geometry": feat.get("geometry"), "properties": props})
    return {"type": "FeatureCollection", "features": features}


def _normalize_zoning_records(city: CityTarget, layers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for layer in layers:
        for feat in layer.get("features", []):
            props = feat.get("properties") or {}
            code = _first_matching_prop(props, LAYER_PROP_CODE_KEYS)
            name = _first_matching_prop(props, LAYER_PROP_NAME_KEYS)
            density = _first_matching_prop(props, LAYER_PROP_DENSITY_KEYS)
            overlay = _first_matching_prop(props, LAYER_PROP_OVERLAY_KEYS)
            rows.append(
                {
                    "city": city.name,
                    "zoning_code": code,
                    "zoning_name": name,
                    "density": density,
                    "overlay": overlay,
                    "source_layer": layer.get("source_layer"),
                    "geometry": feat.get("geometry"),
                }
            )
    return rows


def _build_layer_manifest(city: CityTarget, layer: dict[str, Any]) -> dict[str, Any]:
    sample_features = []
    for feat in layer.get("features", [])[:2]:
        props = feat.get("properties") or {}
        sample_features.append(
            {
                "property_keys": list(props.keys())[:20],
                "property_preview": {k: props[k] for k in list(props.keys())[:8]},
            }
        )
    fields = layer.get("fields", [])
    return {
        "city": city.name,
        "county_name": city.county_name,
        "source_layer": layer.get("source_layer"),
        "layer_name": layer.get("layer_name"),
        "geometry_type": (layer.get("layer_meta") or {}).get("geometryType"),
        "field_names": [str(field.get("name", "")) for field in fields][:80],
        "field_aliases": [str(field.get("alias", "")) for field in fields][:80],
        "feature_count_sampled": layer.get("feature_count", 0),
        "bbox": layer.get("bbox"),
        "initial_category": layer.get("category"),
        "sample_features": sample_features,
        "metadata_owner": layer.get("metadata_owner"),
    }


def _score_layer_manifests_with_llm(city: CityTarget, manifests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not manifests:
        return []
    settings = get_settings()
    if not settings.llm_api_key:
        return _heuristic_manifest_scores(manifests)
    normalized = []
    seen = set()
    chunk_size = 25
    for i in range(0, len(manifests), chunk_size):
        chunk = manifests[i : i + chunk_size]
        trimmed = []
        for row in chunk:
            trimmed.append(
                {
                    "source_layer": row.get("source_layer"),
                    "layer_name": row.get("layer_name"),
                    "geometry_type": row.get("geometry_type"),
                    "field_names": row.get("field_names", [])[:30],
                    "initial_category": row.get("initial_category"),
                    "metadata_owner": row.get("metadata_owner"),
                    "sample_features": row.get("sample_features", [])[:1],
                }
            )
        user_prompt = (
            f"City: {city.name}, Utah; County: {city.county_name}\n"
            "Classify each layer for land-development zoning analysis.\n"
            "Layers JSON:\n"
            f"{json.dumps(trimmed, ensure_ascii=True)}"
        )
        payload = _llm_chat_completion_json(
            api_base=settings.llm_api_base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            system_prompt=LLM_LAYER_SCORER_SYSTEM_PROMPT,
            user_prompt=user_prompt,
        )
        classifications = payload.get("classifications") if isinstance(payload, dict) else None
        if not isinstance(classifications, list):
            continue
        for row in classifications:
            if not isinstance(row, dict):
                continue
            source_layer = str(row.get("source_layer") or "")
            if not source_layer:
                continue
            seen.add(source_layer)
            label = str(row.get("label") or "uncertain")
            if label not in {"core_zoning", "overlay_regulatory", "parcel", "likely_noise", "uncertain"}:
                label = "uncertain"
            try:
                confidence = float(row.get("confidence", 0.5))
            except Exception:
                confidence = 0.5
            normalized.append(
                {
                    "source_layer": source_layer,
                    "label": label,
                    "confidence": max(0.0, min(1.0, confidence)),
                    "reason": str(row.get("reason") or ""),
                    "method": "llm",
                }
            )
    if len(normalized) < len(manifests):
        fallback = _heuristic_manifest_scores([row for row in manifests if row.get("source_layer") not in seen])
        normalized.extend(fallback)
    return normalized


def _heuristic_manifest_scores(manifests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for row in manifests:
        text = " ".join(
            [
                str(row.get("layer_name") or ""),
                " ".join(str(item) for item in row.get("field_names", [])),
                " ".join(str(item) for item in row.get("field_aliases", [])),
            ]
        ).lower()
        label = "uncertain"
        if any(term in text for term in ["parcel", "apn", "taxlot", "cadastre"]):
            label = "parcel"
        elif any(term in text for term in ["overlay", "flood", "wetland", "fault", "wildfire", "wui", "slope"]):
            label = "overlay_regulatory"
        elif any(term in text for term in ["zoning", "zone", "land use", "district", "future land use"]):
            label = "core_zoning"
        if any(term in text for term in ["legend", "bike", "transit", "trail", "park", "imagery", "basemap", "label"]):
            label = "likely_noise"
        out.append(
            {
                "source_layer": row.get("source_layer"),
                "label": label,
                "confidence": 0.55 if label != "uncertain" else 0.4,
                "reason": "heuristic fallback",
                "method": "heuristic",
            }
        )
    return out


def _count_labels(scored_rows: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in scored_rows:
        label = str(row.get("label", "uncertain"))
        counts[label] = counts.get(label, 0) + 1
    return counts


def _llm_chat_completion_json(
    api_base: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
) -> dict[str, Any]:
    response = httpx.post(
        api_base.rstrip("/") + "/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        },
        timeout=120,
    )
    response.raise_for_status()
    payload = response.json()
    choices = payload.get("choices", [])
    if not choices:
        return {}
    message = choices[0].get("message", {})
    content = message.get("content")
    if isinstance(content, str):
        try:
            parsed = json.loads(content)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _copy_documents_with_text_extract(documents: list[dict[str, Any]], docs_dir: Path) -> list[dict[str, Any]]:
    copied = []
    storage = get_storage()
    for doc in documents:
        raw_path = doc.get("blob_path_raw")
        if not raw_path:
            continue
        ext = _infer_extension(doc.get("content_type", ""), raw_path)
        filename = f"{doc.get('source_type','document')}_{hashlib.sha1(raw_path.encode()).hexdigest()[:10]}.{ext}"
        dst = docs_dir / filename
        try:
            blob = storage.read_bytes(raw_path)
            dst.write_bytes(blob)
        except Exception:
            continue
        text = ""
        if ext == "pdf":
            text = _extract_text_from_pdf(blob)
        elif ext in {"html", "txt", "json"}:
            text = blob.decode("utf-8", errors="ignore")
        if text:
            (docs_dir / f"{filename}.txt").write_text(text, encoding="utf-8")
        copied.append(
            {
                "name": doc.get("title"),
                "source_url": doc.get("source_url"),
                "format": ext.upper(),
                "last_updated": doc.get("fetched_at"),
                "filename": filename,
                "text_extracted": bool(text.strip()),
            }
        )
    return copied


def _extract_text_from_pdf(blob: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(blob))
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
        if text.strip():
            return text
    except Exception:
        pass
    # Optional OCR fallback when dependencies exist.
    try:
        import pytesseract  # type: ignore
        from pdf2image import convert_from_bytes  # type: ignore

        pages = convert_from_bytes(blob, first_page=1, last_page=4)
        return "\n".join(pytesseract.image_to_string(page) for page in pages)
    except Exception:
        return ""


def _infer_extension(content_type: str, path: str) -> str:
    ct = (content_type or "").lower()
    if "pdf" in ct or path.endswith(".pdf"):
        return "pdf"
    if "json" in ct or path.endswith(".json"):
        return "json"
    if "html" in ct or path.endswith(".html"):
        return "html"
    return "bin"


def _json_url(url: str) -> str:
    parsed = urlparse(url)
    base = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    if "f=json" in (parsed.query or "").lower():
        return url
    return f"{base}?f=json"


def _normalize_service_url(url: str) -> str:
    return url.split("?")[0].rstrip("/")


def _is_service_or_layer_url(url: str) -> bool:
    return bool(re.search(r"/(MapServer|FeatureServer)(/\d+)?($|\?)", url, re.I))


def _fuzzy_contains(haystack: str, keyword: str) -> bool:
    if keyword in haystack:
        return True
    compact = re.sub(r"[^a-z0-9]", "", haystack)
    compact_keyword = re.sub(r"[^a-z0-9]", "", keyword.lower())
    return compact_keyword in compact


def _first_matching_prop(props: dict[str, Any], keys: list[str]) -> Optional[Any]:
    norm = {str(k).lower(): v for k, v in props.items()}
    for key in keys:
        for prop_name, value in norm.items():
            if key in prop_name:
                return value
    return None


def _compute_bbox(features: list[dict[str, Any]]) -> Optional[tuple[float, float, float, float]]:
    xs: list[float] = []
    ys: list[float] = []
    for feat in features:
        geom = feat.get("geometry") or {}
        _collect_xy(geom, xs, ys)
    if not xs or not ys:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _collect_xy(geom: dict[str, Any], xs: list[float], ys: list[float]) -> None:
    if not isinstance(geom, dict):
        return
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype == "Point" and isinstance(coords, list) and len(coords) >= 2:
        xs.append(float(coords[0]))
        ys.append(float(coords[1]))
        return
    _walk_coords(coords, xs, ys)


def _walk_coords(coords: Any, xs: list[float], ys: list[float]) -> None:
    if isinstance(coords, list):
        if len(coords) >= 2 and isinstance(coords[0], (int, float)) and isinstance(coords[1], (int, float)):
            xs.append(float(coords[0]))
            ys.append(float(coords[1]))
            return
        for item in coords:
            _walk_coords(item, xs, ys)


def _bbox_intersects(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def _esri_to_geojson_geometry(geom: dict[str, Any]) -> Optional[dict[str, Any]]:
    if "x" in geom and "y" in geom:
        return {"type": "Point", "coordinates": [geom["x"], geom["y"]]}
    if "paths" in geom:
        paths = geom.get("paths") or []
        if len(paths) == 1:
            return {"type": "LineString", "coordinates": paths[0]}
        return {"type": "MultiLineString", "coordinates": paths}
    if "rings" in geom:
        return {"type": "Polygon", "coordinates": geom.get("rings") or []}
    return None
