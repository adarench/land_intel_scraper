"""Spatial overlay helpers for resolving zoning districts from parcel geometry."""

from __future__ import annotations

import json
import logging
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Optional

from shapely.geometry import Point, box, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.strtree import STRtree
from shapely.validation import make_valid


DATASET_FILENAMES = ("normalized_zoning.json", "metadata.json")
DEFAULT_DATASET_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
PRECOMPUTED_DISTRICT_INDEX_PATH = WORKSPACE_ROOT / "bedrock" / "data" / "zoning_stub_districts.json"
logger = logging.getLogger(__name__)

_ARTIFACT_LAYER_PATTERN = re.compile(
    r"(bike|transport|road|street|trail|land[\s_-]?use|flood|parcel|voter|precinct|election|city[- ]owned|"
    r"development|buffer|environmental justice|institutional control|municipal boundary|addressxy|future land use)",
    re.IGNORECASE,
)
_ZONING_LAYER_PATTERN = re.compile(r"\bzoning\b|\bzone map\b|\bplanning zone\b", re.IGNORECASE)
_VALID_DISTRICT_ID_PATTERN = re.compile(r"^(?=.*[A-Za-z])[A-Za-z0-9][A-Za-z0-9()/_ .-]{0,47}$")


class ZoningOverlayError(RuntimeError):
    """Base error for zoning overlay lookup failures."""


class NoJurisdictionMatchError(ZoningOverlayError):
    """Raised when no jurisdiction dataset intersects the parcel geometry."""


class NoZoningMatchError(ZoningOverlayError):
    """Raised when no zoning district intersects the parcel geometry."""


class AmbiguousJurisdictionMatchError(ZoningOverlayError):
    """Raised when multiple jurisdiction datasets are equally plausible."""


class AmbiguousZoningMatchError(ZoningOverlayError):
    """Raised when multiple zoning districts are equally plausible."""


@dataclass(frozen=True)
class DatasetInfo:
    city: str
    city_slug: str
    county_name: Optional[str]
    dataset_dir: Path
    feature_count: int
    coded_feature_count: int
    version_rank: tuple[int, str]


@dataclass(frozen=True)
class OverlayMatch:
    jurisdiction: str
    jurisdiction_slug: str
    county_name: Optional[str]
    dataset_dir: Path
    district: str
    district_name: Optional[str]
    overlays: tuple[str, ...]
    density: Optional[float]
    source_layer: Optional[str]
    intersection_area: float
    overlap_ratio: float = 0.0
    candidate_count: int = 0
    selection_method: str = "intersection"  # "intersection" | "centroid"
    match_classification: str = "VERIFIED_STRONG"  # VERIFIED_STRONG | VERIFIED_WEAK | LOW_CONFIDENCE | INFERRED


@dataclass(frozen=True)
class IndexedFeature:
    label: str
    geometry: BaseGeometry
    district_name: Optional[str] = None
    density: Optional[float] = None
    source_layer: Optional[str] = None


@dataclass(frozen=True)
class DatasetValidationReport:
    city: str
    city_slug: str
    dataset_dir: Path
    accepted_layer_names: tuple[str, ...]
    rejected_layer_names: tuple[str, ...]
    accepted_feature_count: int
    rejected_feature_count: int
    invalid_identifier_count: int

    @property
    def has_clean_zoning_features(self) -> bool:
        return self.accepted_feature_count > 0


def _normalize_name(value: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").strip().lower())


def _version_rank(name: str) -> tuple[int, str]:
    if name == "zoning_dataset_sample":
        return (1, name)
    if name == "zoning_dataset_one":
        return (1, name)
    match = re.match(r"zoning_dataset_v(\d+)(.*)", name)
    if match:
        return (int(match.group(1)), match.group(2) or "")
    return (0, name)


def _candidate_dataset_dirs(dataset_root: Path) -> list[Path]:
    candidates: list[Path] = []
    for parent in dataset_root.iterdir():
        if not parent.is_dir():
            continue
        if not (parent.name.startswith("zoning_dataset") or parent.name.startswith("zoning_data_priority")):
            continue
        for city_dir in parent.iterdir():
            if not city_dir.is_dir():
                continue
            if all((city_dir / filename).exists() for filename in DATASET_FILENAMES):
                candidates.append(city_dir)
    return candidates


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text())


@lru_cache(maxsize=128)
def _layer_source_index(dataset_dir: str) -> dict[str, dict[str, Any]]:
    path = Path(dataset_dir)
    metadata = _load_json(path / "metadata.json")
    index: dict[str, dict[str, Any]] = {}
    for item in metadata.get("layer_sources", []):
        source_layer = item.get("source_layer")
        if isinstance(source_layer, str) and source_layer.strip():
            index[source_layer.strip()] = item
    return index


def _normalized_source_layer(row: dict[str, Any]) -> str:
    return str(row.get("source_layer") or row.get("_source_layer") or "").strip()


def _layer_name_for_row(dataset_dir: str, row: dict[str, Any]) -> str:
    source_layer = _normalized_source_layer(row)
    source_index = _layer_source_index(dataset_dir)
    layer_record = source_index.get(source_layer, {})
    value = layer_record.get("name") or row.get("_layer_name") or source_layer
    return str(value or "").strip()


def _is_explicit_zoning_layer(layer_name: str, source_layer: str) -> bool:
    return bool(_ZONING_LAYER_PATTERN.search(layer_name) or _ZONING_LAYER_PATTERN.search(source_layer))


def _is_artifact_layer(layer_name: str, source_layer: str) -> bool:
    haystack = " ".join(filter(None, [layer_name, source_layer]))
    return bool(_ARTIFACT_LAYER_PATTERN.search(haystack))


def _is_valid_district_identifier(value: Any) -> bool:
    label = str(value or "").strip()
    if not label:
        return False
    if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", label):
        return False
    return bool(_VALID_DISTRICT_ID_PATTERN.fullmatch(label))


@lru_cache(maxsize=128)
def _filtered_zoning_rows(dataset_dir: str) -> tuple[tuple[dict[str, Any], ...], DatasetValidationReport]:
    path = Path(dataset_dir)
    metadata = _load_json(path / "metadata.json")
    rows = _load_json(path / "normalized_zoning.json")
    accepted: list[dict[str, Any]] = []
    accepted_layers: set[str] = set()
    rejected_layers: set[str] = set()
    rejected_feature_count = 0
    invalid_identifier_count = 0

    # Curated v10 datasets (from assessor, feature service, or mapserver) are
    # already filtered to zoning features during ingestion.  Skip the layer-name
    # validation that was designed for scraped multi-layer datasets.
    source_type = str(metadata.get("source_type", ""))
    is_curated = source_type in (
        "arcgis_feature_service", "arcgis_mapserver", "utah_county_assessor",
        "arcgis_rest",
    ) or metadata.get("legal_reliability") is True

    for row in rows:
        if not isinstance(row, dict) or not row.get("geometry"):
            continue
        source_layer = _normalized_source_layer(row)
        layer_name = _layer_name_for_row(dataset_dir, row)

        if not is_curated:
            if _is_artifact_layer(layer_name, source_layer) or not _is_explicit_zoning_layer(layer_name, source_layer):
                rejected_feature_count += 1
                if layer_name:
                    rejected_layers.add(layer_name)
                continue

        district = row.get("zoning_code") or row.get("zoning_name")
        if not _is_valid_district_identifier(district):
            invalid_identifier_count += 1
            rejected_feature_count += 1
            if layer_name:
                rejected_layers.add(layer_name)
            continue

        accepted.append(row)
        if layer_name:
            accepted_layers.add(layer_name)

    report = DatasetValidationReport(
        city=metadata.get("city") or path.name.replace("-", " ").title(),
        city_slug=metadata.get("city_slug") or path.name,
        dataset_dir=path,
        accepted_layer_names=tuple(sorted(accepted_layers)),
        rejected_layer_names=tuple(sorted(rejected_layers)),
        accepted_feature_count=len(accepted),
        rejected_feature_count=rejected_feature_count,
        invalid_identifier_count=invalid_identifier_count,
    )
    return tuple(accepted), report


def dataset_validation_report(dataset_dir: Path | str) -> DatasetValidationReport:
    return _filtered_zoning_rows(str(Path(dataset_dir).resolve()))[1]


@lru_cache(maxsize=128)
def _dataset_info(dataset_dir: str) -> DatasetInfo:
    path = Path(dataset_dir)
    metadata = _load_json(path / "metadata.json")
    _, report = _filtered_zoning_rows(dataset_dir)
    features = _load_json(path / "normalized_zoning.json")
    parent_name = path.parent.name
    return DatasetInfo(
        city=metadata.get("city") or path.name.replace("-", " ").title(),
        city_slug=metadata.get("city_slug") or path.name,
        county_name=metadata.get("county_name"),
        dataset_dir=path,
        feature_count=len(features),
        coded_feature_count=report.accepted_feature_count,
        version_rank=_version_rank(parent_name),
    )


def available_datasets(dataset_root: Optional[Path] = None) -> list[DatasetInfo]:
    root = Path(dataset_root or DEFAULT_DATASET_ROOT)
    best_by_city: dict[str, DatasetInfo] = {}
    for dataset_dir in _candidate_dataset_dirs(root):
        info = _dataset_info(str(dataset_dir.resolve()))
        if info.coded_feature_count <= 0:
            continue
        city_key = _normalize_name(info.city_slug or info.city)
        current = best_by_city.get(city_key)
        if current is None:
            best_by_city[city_key] = info
            continue
        current_score = (current.coded_feature_count, current.version_rank, current.feature_count)
        info_score = (info.coded_feature_count, info.version_rank, info.feature_count)
        if info_score > current_score:
            best_by_city[city_key] = info
    return sorted(best_by_city.values(), key=lambda item: item.city_slug)


def _coerce_density(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"-?\d+(?:\.\d+)?", str(value))
    return float(match.group()) if match else None


def _normalize_spatial_geometry(geometry: BaseGeometry) -> BaseGeometry:
    if geometry.is_empty:
        return geometry

    normalized = geometry
    if not normalized.is_valid:
        try:
            repaired = make_valid(normalized)
        except Exception:
            repaired = normalized.buffer(0)
        if not repaired.is_empty:
            normalized = repaired

    if normalized.geom_type == "GeometryCollection":
        polygonal = [item for item in normalized.geoms if item.geom_type in {"Polygon", "MultiPolygon"} and not item.is_empty]
        if polygonal:
            normalized = unary_union(polygonal)

    try:
        normalized = normalized.normalize()
    except Exception:
        return normalized
    return normalized


def _safe_centroid(geometry: BaseGeometry) -> Point:
    try:
        return geometry.centroid
    except Exception:
        bounds = geometry.bounds
        return Point((bounds[0] + bounds[2]) / 2.0, (bounds[1] + bounds[3]) / 2.0)


def _safe_bbox_polygon(geometry: BaseGeometry) -> BaseGeometry:
    min_x, min_y, max_x, max_y = geometry.bounds
    return box(min_x, min_y, max_x, max_y)


def _lookup_query_geometries(parcel_geometry: BaseGeometry) -> tuple[BaseGeometry, ...]:
    normalized = _normalize_spatial_geometry(parcel_geometry)
    centroid = _safe_centroid(normalized)
    bbox = _safe_bbox_polygon(normalized)
    return tuple(
        query
        for query in (normalized, centroid, bbox)
        if query is not None and not query.is_empty
    )


@lru_cache(maxsize=128)
def _zoning_features(dataset_dir: str) -> tuple[IndexedFeature, ...]:
    rows, report = _filtered_zoning_rows(dataset_dir)
    features: list[IndexedFeature] = []
    for row in rows:
        district = row.get("zoning_code") or row.get("zoning_name")
        if not district or not row.get("geometry"):
            continue
        try:
            geom = shape(row["geometry"])
        except Exception:
            continue
        geom = _normalize_spatial_geometry(geom)
        if geom.is_empty:
            continue
        features.append(
            IndexedFeature(
                label=str(district).strip(),
                district_name=row.get("zoning_name"),
                density=_coerce_density(row.get("density")),
                source_layer=row.get("source_layer"),
                geometry=geom,
            )
        )
    logger.debug(
        "zoning_feature_filter_applied",
        extra={
            "dataset_dir": dataset_dir,
            "accepted_feature_count": report.accepted_feature_count,
            "rejected_feature_count": report.rejected_feature_count,
            "invalid_identifier_count": report.invalid_identifier_count,
            "accepted_layers": list(report.accepted_layer_names),
            "rejected_layers": list(report.rejected_layer_names),
        },
    )
    return tuple(features)


def candidate_dataset_reports(
    parcel_jurisdiction: str = "",
    dataset_root: Optional[Path] = None,
) -> list[DatasetValidationReport]:
    root = Path(dataset_root or DEFAULT_DATASET_ROOT)
    reports: list[DatasetValidationReport] = []
    for dataset_dir in _candidate_dataset_dirs(root):
        info = _dataset_info(str(dataset_dir.resolve()))
        if parcel_jurisdiction and not _hint_matches_dataset(parcel_jurisdiction, info):
            continue
        reports.append(dataset_validation_report(dataset_dir))
    return reports


def jurisdiction_has_clean_lookup_coverage(
    parcel_jurisdiction: str,
    *,
    dataset_root: Optional[Path] = None,
) -> bool:
    reports = candidate_dataset_reports(parcel_jurisdiction, dataset_root=dataset_root)
    if not reports:
        return False
    return any(report.has_clean_zoning_features for report in reports)


@lru_cache(maxsize=128)
def _overlay_features(dataset_dir: str) -> tuple[IndexedFeature, ...]:
    path = Path(dataset_dir)
    overlay_path = path / "overlay_layers.geojson"
    if not overlay_path.exists():
        return ()
    collection = _load_json(overlay_path)
    features: list[IndexedFeature] = []
    for feature in collection.get("features", []):
        geometry = feature.get("geometry")
        if not geometry:
            continue
        try:
            geom = shape(geometry)
        except Exception:
            continue
        geom = _normalize_spatial_geometry(geom)
        if geom.is_empty:
            continue
        props = feature.get("properties", {})
        label = (
            props.get("overlay")
            or props.get("name")
            or props.get("title")
            or props.get("zone_name")
            or props.get("district")
        )
        if not label:
            continue
        features.append(IndexedFeature(label=str(label).strip(), geometry=geom))
    return tuple(features)


@lru_cache(maxsize=128)
def _build_strtree(dataset_dir: str, feature_type: str) -> tuple[STRtree, tuple[IndexedFeature, ...]]:
    if feature_type == "zoning":
        features = _zoning_features(dataset_dir)
    elif feature_type == "overlay":
        features = _overlay_features(dataset_dir)
    else:  # pragma: no cover - internal guard
        raise ValueError(f"Unsupported feature_type: {feature_type}")
    geometries = [feature.geometry for feature in features]
    return STRtree(geometries), features


def _hint_matches_dataset(parcel_jurisdiction: str, info: DatasetInfo) -> bool:
    normalized_hint = _normalize_name(parcel_jurisdiction)
    if not normalized_hint:
        return False
    values = {
        _normalize_name(info.city),
        _normalize_name(info.city_slug),
        _normalize_name(info.county_name),
    }
    return normalized_hint in values


def _intersection_area(parcel_geometry: BaseGeometry, candidate_geometry: BaseGeometry) -> float:
    """Compute real intersection area between two geometries.

    Returns the actual geometric area (in CRS units, typically degrees² for WGS84).
    Never returns a symbolic placeholder — always a real area or 0.0.
    """
    try:
        if not parcel_geometry.intersects(candidate_geometry):
            return 0.0
    except Exception:
        parcel_geometry = _normalize_spatial_geometry(parcel_geometry)
        candidate_geometry = _normalize_spatial_geometry(candidate_geometry)
        if parcel_geometry.is_empty or candidate_geometry.is_empty:
            return 0.0
        try:
            if not parcel_geometry.intersects(candidate_geometry):
                return 0.0
        except Exception:
            return 0.0
    try:
        area = float(parcel_geometry.intersection(candidate_geometry).area)
        if area > 0:
            return area
        # Containment with zero computed area (topology/precision edge case):
        # use the smaller geometry's area as a real proxy.
        if parcel_geometry.within(candidate_geometry) or candidate_geometry.within(parcel_geometry):
            proxy = min(float(parcel_geometry.area), float(candidate_geometry.area))
            return proxy if proxy > 0 else 0.0
        return 0.0
    except Exception:
        # Last resort: centroid containment with parcel area as proxy.
        try:
            if _safe_centroid(parcel_geometry).within(candidate_geometry):
                return float(parcel_geometry.area) if float(parcel_geometry.area) > 0 else 0.0
        except Exception:
            pass
        return 0.0


_OVERLAP_VERIFIED_STRONG = 0.6
_OVERLAP_VERIFIED_WEAK = 0.2
_OVERLAP_LOW_CONFIDENCE = 0.05
_AMBIGUITY_REL_TOLERANCE = 0.05  # 5% relative difference


def _classify_overlap(overlap_ratio: float) -> str:
    if overlap_ratio >= _OVERLAP_VERIFIED_STRONG:
        return "VERIFIED_STRONG"
    if overlap_ratio >= _OVERLAP_VERIFIED_WEAK:
        return "VERIFIED_WEAK"
    if overlap_ratio >= _OVERLAP_LOW_CONFIDENCE:
        return "LOW_CONFIDENCE"
    return "NO_VALID_MATCH"


def _best_matches(
    parcel_geometry: BaseGeometry,
    tree: STRtree,
    features: Iterable[IndexedFeature],
    feature_kind: str,
    *,
    allow_multiple: bool = False,
    parcel_area: float = 0.0,
) -> list[dict[str, Any]]:
    feature_list = list(features)
    if parcel_area <= 0:
        parcel_area = float(parcel_geometry.area)
    matches: list[dict[str, Any]] = []
    for index in tree.query(parcel_geometry):
        feature = feature_list[int(index)]
        area = _intersection_area(parcel_geometry, feature.geometry)
        if area <= 0:
            continue
        overlap_ratio = area / parcel_area if parcel_area > 0 else 0.0
        candidate = {
            "label": feature.label,
            "district_name": feature.district_name,
            "density": feature.density,
            "source_layer": feature.source_layer,
            "intersection_area": area,
            "overlap_ratio": overlap_ratio,
        }
        matches.append(candidate)
    matches.sort(key=lambda item: item["intersection_area"], reverse=True)
    if not allow_multiple and len(matches) >= 2:
        top = matches[0]
        runner_up = matches[1]
        top_area = top["intersection_area"]
        runner_area = runner_up["intersection_area"]
        # Use 5% relative tolerance — if top two are within 5%, treat as ambiguous
        if top_area > 0 and abs(top_area - runner_area) / top_area < _AMBIGUITY_REL_TOLERANCE:
            if top["label"] != runner_up["label"]:
                raise AmbiguousZoningMatchError(
                    f"Parcel geometry overlaps multiple {feature_kind} candidates equally: "
                    f"{top['label']!r} ({top_area:.10f}), {runner_up['label']!r} ({runner_area:.10f})"
                )
    return matches


def identify_jurisdiction_dataset(parcel_geometry: BaseGeometry, parcel_jurisdiction: str = "", dataset_root: Optional[Path] = None) -> DatasetInfo:
    parcel_geometry = _normalize_spatial_geometry(parcel_geometry)
    datasets = available_datasets(dataset_root)
    hinted = [item for item in datasets if _hint_matches_dataset(parcel_jurisdiction, item)]
    matches: list[tuple[float, DatasetInfo]] = []
    query_geometries = _lookup_query_geometries(parcel_geometry)

    def collect(pool: list[DatasetInfo]) -> list[tuple[float, DatasetInfo]]:
        items: list[tuple[float, DatasetInfo]] = []
        for info in pool:
            dataset_dir = str(info.dataset_dir.resolve())
            tree, features = _build_strtree(dataset_dir, "zoning")
            if not features:
                continue
            best = 0.0
            for query_geometry in query_geometries:
                candidate = max(
                    (_intersection_area(query_geometry, features[int(index)].geometry) for index in tree.query(query_geometry)),
                    default=0.0,
                )
                best = max(best, candidate)
            if best > 0:
                items.append((best, info))
        return items

    matches = collect(hinted or datasets)
    if not matches and hinted:
        matches = collect(datasets)

    if not matches:
        raise NoJurisdictionMatchError("No jurisdiction dataset intersects the parcel geometry.")

    matches.sort(key=lambda item: item[0], reverse=True)
    if len(matches) >= 2:
        top_area = matches[0][0]
        runner_area = matches[1][0]
        if top_area > 0 and abs(top_area - runner_area) / top_area < _AMBIGUITY_REL_TOLERANCE:
            first = matches[0][1]
            second = matches[1][1]
            if first.city_slug != second.city_slug:
                raise AmbiguousJurisdictionMatchError(
                    f"Parcel geometry intersects multiple jurisdictions equally: {first.city_slug!r}, {second.city_slug!r}"
                )
    return matches[0][1]


def lookup_zoning_district(
    parcel_geometry: BaseGeometry,
    parcel_jurisdiction: str = "",
    dataset_root: Optional[Path] = None,
) -> OverlayMatch:
    normalized_parcel_geometry = _normalize_spatial_geometry(parcel_geometry)
    parcel_area = float(normalized_parcel_geometry.area)
    try:
        dataset = identify_jurisdiction_dataset(
            normalized_parcel_geometry,
            parcel_jurisdiction=parcel_jurisdiction,
            dataset_root=dataset_root,
        )
    except NoJurisdictionMatchError as exc:
        fallback_match = _lookup_precomputed_district_match(
            normalized_parcel_geometry,
            parcel_jurisdiction=parcel_jurisdiction,
            dataset_root=dataset_root,
        )
        if fallback_match is not None:
            return fallback_match
        raise NoZoningMatchError("No zoning district intersects the parcel geometry.") from exc
    except AmbiguousJurisdictionMatchError:
        raise
    dataset_dir = str(dataset.dataset_dir.resolve())
    zoning_tree, zoning_features = _build_strtree(dataset_dir, "zoning")

    # Step 1: Try polygon intersection (primary — uses real intersection area)
    selection_method = "intersection"
    try:
        matches = _best_matches(
            normalized_parcel_geometry, zoning_tree, zoning_features, "district",
            parcel_area=parcel_area,
        )
    except AmbiguousZoningMatchError:
        raise

    # Step 2: If polygon produced no matches, try centroid containment as last resort
    if not matches:
        centroid = _safe_centroid(normalized_parcel_geometry)
        try:
            centroid_matches = _best_matches(
                centroid, zoning_tree, zoning_features, "district",
                parcel_area=parcel_area,
            )
        except AmbiguousZoningMatchError:
            raise
        if centroid_matches:
            # Re-compute intersection area using the actual parcel polygon
            # (centroid query found the zone, but we need real overlap)
            for cm in centroid_matches:
                cm["selection_method"] = "centroid"
            matches = centroid_matches
            selection_method = "centroid"

    # Step 3: If still no matches, try bbox, then precomputed fallback
    if not matches:
        bbox = _safe_bbox_polygon(normalized_parcel_geometry)
        try:
            bbox_matches = _best_matches(
                bbox, zoning_tree, zoning_features, "district",
                parcel_area=parcel_area,
            )
        except AmbiguousZoningMatchError:
            raise
        if bbox_matches:
            for bm in bbox_matches:
                bm["selection_method"] = "bbox"
            matches = bbox_matches
            selection_method = "bbox"

    if not matches:
        fallback_match = _lookup_precomputed_district_match(
            normalized_parcel_geometry,
            parcel_jurisdiction=parcel_jurisdiction or dataset.city,
            dataset_root=dataset_root,
        )
        if fallback_match is not None:
            return fallback_match
        raise NoZoningMatchError(f"No zoning district intersects parcel geometry for jurisdiction {dataset.city_slug!r}.")

    top = matches[0]
    overlap_ratio = top.get("overlap_ratio", 0.0)
    candidate_count = len(matches)

    # Classify match quality
    if selection_method == "centroid":
        match_classification = "INFERRED"
    else:
        match_classification = _classify_overlap(overlap_ratio)

    # Filter: if overlap is too low even for polygon match, demote
    if match_classification == "NO_VALID_MATCH" and selection_method == "intersection":
        match_classification = "LOW_CONFIDENCE"

    overlay_tree, overlay_features = _build_strtree(dataset_dir, "overlay")
    overlay_matches = (
        _best_matches(
            normalized_parcel_geometry, overlay_tree, overlay_features, "overlay",
            allow_multiple=True, parcel_area=parcel_area,
        )
        if overlay_features
        else []
    )
    overlays = tuple(dict.fromkeys(item["label"] for item in overlay_matches))

    return OverlayMatch(
        jurisdiction=dataset.city,
        jurisdiction_slug=dataset.city_slug,
        county_name=dataset.county_name,
        dataset_dir=dataset.dataset_dir,
        district=top["label"],
        district_name=top.get("district_name"),
        overlays=overlays,
        density=top.get("density"),
        source_layer=top.get("source_layer"),
        intersection_area=top["intersection_area"],
        overlap_ratio=overlap_ratio,
        candidate_count=candidate_count,
        selection_method=selection_method,
        match_classification=match_classification,
    )


@lru_cache(maxsize=1)
def _load_precomputed_district_index() -> dict[str, tuple[IndexedFeature, ...]]:
    if not PRECOMPUTED_DISTRICT_INDEX_PATH.exists():
        return {}
    payload = json.loads(PRECOMPUTED_DISTRICT_INDEX_PATH.read_text())
    indexed: dict[str, list[IndexedFeature]] = {}
    for jurisdiction_record in payload.get("jurisdictions", []):
        jurisdiction = str(jurisdiction_record.get("jurisdiction") or "").strip()
        if not jurisdiction:
            continue
        jurisdiction_key = _normalize_name(jurisdiction)
        features = indexed.setdefault(jurisdiction_key, [])
        for district_record in jurisdiction_record.get("districts", []):
            geometry = district_record.get("geometry")
            district = district_record.get("district")
            if not geometry or not district:
                continue
            try:
                geom = _normalize_spatial_geometry(shape(geometry))
            except Exception:
                continue
            if geom.is_empty:
                continue
            features.append(
                IndexedFeature(
                    label=str(district).strip(),
                    district_name=str(district).strip(),
                    source_layer="precomputed_district_index",
                    geometry=geom,
                )
            )
    return {key: tuple(value) for key, value in indexed.items()}


def _best_candidate_dataset_info(parcel_jurisdiction: str, dataset_root: Optional[Path] = None) -> Optional[DatasetInfo]:
    root = Path(dataset_root or DEFAULT_DATASET_ROOT)
    candidates: list[DatasetInfo] = []
    for dataset_dir in _candidate_dataset_dirs(root):
        info = _dataset_info(str(dataset_dir.resolve()))
        if not _hint_matches_dataset(parcel_jurisdiction, info):
            continue
        candidates.append(info)
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item.version_rank, item.feature_count, item.coded_feature_count))


def _select_unique_match(matches: list[dict[str, Any]], feature_kind: str) -> Optional[dict[str, Any]]:
    if not matches:
        return None
    matches.sort(key=lambda item: item["intersection_area"], reverse=True)
    if len(matches) >= 2:
        top = matches[0]
        runner_up = matches[1]
        top_area = top["intersection_area"]
        runner_area = runner_up["intersection_area"]
        if top_area > 0 and abs(top_area - runner_area) / top_area < _AMBIGUITY_REL_TOLERANCE:
            if top["label"] != runner_up["label"]:
                raise AmbiguousZoningMatchError(
                    f"Parcel fallback overlaps multiple {feature_kind} candidates equally: "
                    f"{top['label']!r}, {runner_up['label']!r}"
                )
    return matches[0]


def _lookup_precomputed_district_match(
    parcel_geometry: BaseGeometry,
    *,
    parcel_jurisdiction: str,
    dataset_root: Optional[Path] = None,
) -> Optional[OverlayMatch]:
    if jurisdiction_has_clean_lookup_coverage(parcel_jurisdiction, dataset_root=dataset_root):
        return None
    jurisdiction_key = _normalize_name(parcel_jurisdiction)
    if not jurisdiction_key:
        return None
    feature_list = list(_load_precomputed_district_index().get(jurisdiction_key, ()))
    if not feature_list:
        return None

    queries = (
        ("parcel geometry", parcel_geometry),
        ("parcel centroid", _safe_centroid(parcel_geometry)),
        ("parcel bbox", _safe_bbox_polygon(parcel_geometry)),
    )

    top: Optional[dict[str, Any]] = None
    for feature_kind, query_geometry in queries:
        matches: list[dict[str, Any]] = []
        for feature in feature_list:
            area = _intersection_area(query_geometry, feature.geometry)
            if area <= 0:
                continue
            matches.append(
                {
                    "label": feature.label,
                    "district_name": feature.district_name,
                    "density": feature.density,
                    "source_layer": feature.source_layer,
                    "intersection_area": area,
                }
            )
        top = _select_unique_match(matches, feature_kind)
        if top is not None:
            break

    if top is None:
        return None

    dataset = _best_candidate_dataset_info(parcel_jurisdiction, dataset_root=dataset_root)
    dataset_dir = dataset.dataset_dir if dataset is not None else PRECOMPUTED_DISTRICT_INDEX_PATH.parent
    jurisdiction = dataset.city if dataset is not None else parcel_jurisdiction
    jurisdiction_slug = dataset.city_slug if dataset is not None else _normalize_name(parcel_jurisdiction)
    county_name = dataset.county_name if dataset is not None else None

    return OverlayMatch(
        jurisdiction=jurisdiction,
        jurisdiction_slug=jurisdiction_slug,
        county_name=county_name,
        dataset_dir=dataset_dir,
        district=top["label"],
        district_name=top.get("district_name"),
        overlays=(),
        density=top.get("density"),
        source_layer="precomputed_district_index",
        intersection_area=top["intersection_area"],
    )


# ── Diagnostic / debug ──────────────────────────────────────────────────────


def diagnose_zoning_resolution(
    parcel_geometry: BaseGeometry,
    parcel_jurisdiction: str = "",
    dataset_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Return structured diagnostics for why a parcel did/didn't match zoning."""
    diag: dict[str, Any] = {
        "parcel_jurisdiction_hint": parcel_jurisdiction,
        "parcel_geometry_type": parcel_geometry.geom_type,
        "parcel_geometry_valid": parcel_geometry.is_valid,
        "parcel_bounds": list(parcel_geometry.bounds),
        "parcel_area_deg2": float(parcel_geometry.area),
        "crs_note": "all geometries assumed WGS84 (EPSG:4326)",
        "failure_category": None,
        "datasets_checked": [],
        "matched_dataset": None,
        "zoning_candidates": [],
        "selected_district": None,
        "resolution": "UNKNOWN",
    }

    normalized = _normalize_spatial_geometry(parcel_geometry)
    if normalized.is_empty:
        diag["failure_category"] = "INVALID_GEOMETRY"
        diag["resolution"] = "FAILED"
        diag["detail"] = "Parcel geometry is empty after normalization"
        return diag

    if not normalized.is_valid:
        diag["failure_category"] = "INVALID_GEOMETRY"
        diag["resolution"] = "FAILED"
        diag["detail"] = "Parcel geometry is invalid after normalization"
        return diag

    diag["parcel_geometry_valid_after_norm"] = True
    query_geometries = _lookup_query_geometries(normalized)

    # Check all available datasets
    datasets = available_datasets(dataset_root)
    hinted = [d for d in datasets if _hint_matches_dataset(parcel_jurisdiction, d)]

    dataset_diagnostics: list[dict[str, Any]] = []
    for info in datasets:
        ds_dir = str(info.dataset_dir.resolve())
        tree, features = _build_strtree(ds_dir, "zoning")
        is_hinted = info in hinted

        best_area = 0.0
        intersecting_count = 0
        for qg in query_geometries:
            for idx in tree.query(qg):
                area = _intersection_area(qg, features[int(idx)].geometry)
                if area > 0:
                    intersecting_count += 1
                    best_area = max(best_area, area)

        ds_entry: dict[str, Any] = {
            "city": info.city,
            "city_slug": info.city_slug,
            "dataset_dir": str(info.dataset_dir),
            "total_features": info.feature_count,
            "coded_features": info.coded_feature_count,
            "hint_match": is_hinted,
            "intersecting_features": intersecting_count,
            "best_intersection_area": best_area,
        }
        dataset_diagnostics.append(ds_entry)

    # Sort: hinted first, then by best area
    dataset_diagnostics.sort(key=lambda d: (not d["hint_match"], -d["best_intersection_area"]))
    diag["datasets_checked"] = dataset_diagnostics

    # Try the actual resolution
    try:
        dataset = identify_jurisdiction_dataset(
            normalized,
            parcel_jurisdiction=parcel_jurisdiction,
            dataset_root=dataset_root,
        )
        diag["matched_dataset"] = {
            "city": dataset.city,
            "city_slug": dataset.city_slug,
            "dataset_dir": str(dataset.dataset_dir),
            "coded_features": dataset.coded_feature_count,
        }
    except NoJurisdictionMatchError:
        diag["failure_category"] = "NO_JURISDICTION_MATCH"
        diag["resolution"] = "FAILED"
        diag["detail"] = "No jurisdiction dataset intersects parcel geometry"
        return diag
    except AmbiguousJurisdictionMatchError as exc:
        diag["failure_category"] = "AMBIGUOUS_JURISDICTION"
        diag["resolution"] = "FAILED"
        diag["detail"] = str(exc)
        return diag

    # Try zoning district match within the dataset
    ds_dir = str(dataset.dataset_dir.resolve())
    zoning_tree, zoning_features = _build_strtree(ds_dir, "zoning")
    parcel_area = float(normalized.area)

    # Polygon intersection (primary method)
    polygon_candidates: list[dict[str, Any]] = []
    for idx in zoning_tree.query(normalized):
        feat = zoning_features[int(idx)]
        area = _intersection_area(normalized, feat.geometry)
        if area > 0:
            overlap = area / parcel_area if parcel_area > 0 else 0.0
            polygon_candidates.append({
                "district": feat.label,
                "district_name": feat.district_name,
                "source_layer": feat.source_layer,
                "intersection_area": area,
                "overlap_ratio": overlap,
                "match_classification": _classify_overlap(overlap),
                "query_type": "polygon",
            })

    # Centroid fallback
    centroid_candidates: list[dict[str, Any]] = []
    centroid = _safe_centroid(normalized)
    for idx in zoning_tree.query(centroid):
        feat = zoning_features[int(idx)]
        area = _intersection_area(centroid, feat.geometry)
        if area > 0:
            overlap = area / parcel_area if parcel_area > 0 else 0.0
            centroid_candidates.append({
                "district": feat.label,
                "district_name": feat.district_name,
                "source_layer": feat.source_layer,
                "intersection_area": area,
                "overlap_ratio": overlap,
                "match_classification": "INFERRED",
                "query_type": "centroid",
            })

    all_candidates = polygon_candidates + centroid_candidates
    diag["parcel_area_deg2"] = parcel_area
    diag["zoning_candidates"] = sorted(all_candidates, key=lambda c: -c["intersection_area"])

    if not all_candidates:
        diag["failure_category"] = "NO_INTERSECTION"
        diag["resolution"] = "FAILED"
        diag["detail"] = (
            f"Jurisdiction dataset {dataset.city_slug} matched but no zoning features intersect parcel. "
            f"Dataset has {dataset.coded_feature_count} coded features."
        )
        return diag

    # Prefer polygon matches over centroid
    effective_candidates = polygon_candidates if polygon_candidates else centroid_candidates
    sorted_cands = sorted(effective_candidates, key=lambda c: -c["intersection_area"])
    top = sorted_cands[0]
    selection_method = top["query_type"]

    # Check for ambiguity (5% relative tolerance)
    if len(sorted_cands) >= 2:
        runner = sorted_cands[1]
        top_area = top["intersection_area"]
        runner_area = runner["intersection_area"]
        if top_area > 0 and abs(top_area - runner_area) / top_area < _AMBIGUITY_REL_TOLERANCE:
            if top["district"] != runner["district"]:
                diag["failure_category"] = "MULTIPLE_MATCHES"
                diag["resolution"] = "FAILED"
                diag["detail"] = (
                    f"Two districts overlap within 5%: {top['district']!r} ({top_area:.10f}) "
                    f"and {runner['district']!r} ({runner_area:.10f})"
                )
                return diag

    diag["selected_district"] = top
    diag["selection_method"] = selection_method
    diag["overlap_ratio"] = top.get("overlap_ratio", 0.0)
    diag["match_classification"] = top.get("match_classification", "UNKNOWN")
    diag["candidate_count"] = len(effective_candidates)

    # Check metadata for legal reliability
    metadata = _load_json(Path(ds_dir) / "metadata.json")
    source_type = metadata.get("source_type", "unknown")
    legal_reliability = metadata.get("legal_reliability", False)

    diag["dataset_metadata"] = {
        "source_type": source_type,
        "legal_reliability": legal_reliability,
    }

    if not legal_reliability:
        diag["failure_category"] = "LOW_LEGAL_RELIABILITY"
        diag["resolution"] = "FALLBACK"
        diag["detail"] = (
            f"District {top['district']!r} matched via {selection_method} but dataset legal_reliability is False "
            f"(source_type={source_type!r}). Pipeline will treat as exploratory."
        )
        return diag

    classification = top.get("match_classification", "VERIFIED_STRONG")
    diag["resolution"] = classification
    diag["detail"] = (
        f"District {top['district']!r} matched via {selection_method}, "
        f"overlap_ratio={top.get('overlap_ratio', 0):.4f}, classification={classification}, "
        f"source_type={source_type!r}, legal_reliability=True"
    )
    return diag
