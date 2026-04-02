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
        if parcel_geometry.within(candidate_geometry) or candidate_geometry.within(parcel_geometry):
            return 1.0
        return 0.0
    except Exception:
        if _safe_centroid(parcel_geometry).within(candidate_geometry):
            return 1.0
        return 0.0


def _best_matches(
    parcel_geometry: BaseGeometry,
    tree: STRtree,
    features: Iterable[IndexedFeature],
    feature_kind: str,
    *,
    allow_multiple: bool = False,
) -> list[dict[str, Any]]:
    feature_list = list(features)
    matches: list[dict[str, Any]] = []
    for index in tree.query(parcel_geometry):
        feature = feature_list[int(index)]
        area = _intersection_area(parcel_geometry, feature.geometry)
        if area <= 0:
            continue
        candidate = {
            "label": feature.label,
            "district_name": feature.district_name,
            "density": feature.density,
            "source_layer": feature.source_layer,
            "intersection_area": area,
        }
        matches.append(candidate)
    matches.sort(key=lambda item: item["intersection_area"], reverse=True)
    if not allow_multiple and len(matches) >= 2:
        top = matches[0]
        runner_up = matches[1]
        if math.isclose(top["intersection_area"], runner_up["intersection_area"], rel_tol=0.0, abs_tol=1e-12):
            if top["label"] != runner_up["label"]:
                raise AmbiguousZoningMatchError(
                    f"Parcel geometry overlaps multiple {feature_kind} candidates equally: "
                    f"{top['label']!r}, {runner_up['label']!r}"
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
    if len(matches) >= 2 and math.isclose(matches[0][0], matches[1][0], rel_tol=0.0, abs_tol=1e-12):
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
    query_geometries = _lookup_query_geometries(normalized_parcel_geometry)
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
    matches: list[dict[str, Any]] = []
    for query_geometry in query_geometries:
        try:
            matches = _best_matches(query_geometry, zoning_tree, zoning_features, "district")
        except AmbiguousZoningMatchError:
            raise
        if matches:
            break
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
    overlay_tree, overlay_features = _build_strtree(dataset_dir, "overlay")
    overlay_matches = (
        _best_matches(normalized_parcel_geometry, overlay_tree, overlay_features, "overlay", allow_multiple=True)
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
        if math.isclose(top["intersection_area"], runner_up["intersection_area"], rel_tol=0.0, abs_tol=1e-12):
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
