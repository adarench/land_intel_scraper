"""Normalize zoning rule payloads into a stable Bedrock-friendly shape."""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from .zoning_code_rules import district_usability_hints, lookup_normalized_rule
from .zoning_overlay import OverlayMatch


RULE_FILENAMES = (
    "district_rules.json",
    "zoning_rules.json",
    "rules.json",
    "development_standards.json",
)
ZONING_LAYER_FILENAMES = ("zoning_layers.geojson",)
logger = logging.getLogger(__name__)
LAYOUT_REQUIRED_FIELDS = (
    "min_lot_size_sqft",
    "max_units_per_acre",
    "setbacks.front",
    "setbacks.side",
    "setbacks.rear",
)


def _normalize_key(value: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").strip().lower())


def _coerce_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"-?\d+(?:\.\d+)?", str(value))
    return float(match.group()) if match else None


def _normalize_lot_size_sqft(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    text = str(value).strip().lower()
    numeric = _coerce_float(text)
    if numeric is None:
        return None
    if "acre" in text or re.search(r"\bac\b", text):
        return numeric * 43560.0
    return numeric


def _normalize_lot_coverage(value: Any) -> Optional[float]:
    numeric = _coerce_float(value)
    if numeric is None:
        return None
    if numeric > 1:
        if numeric <= 100:
            return numeric / 100.0
    return numeric


def _first_present(record: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in record and record[key] not in (None, ""):
            return record[key]
    return None


def _normalize_setbacks(record: dict[str, Any]) -> dict[str, Optional[float]]:
    raw = record.get("setbacks") or {}
    if not isinstance(raw, dict):
        raw = {}
    front = raw.get("front")
    if front in (None, ""):
        front = _first_present(record, "front_setback_ft", "min_front_setback_ft", "FRONT_YARD", "front_yard")
    side = raw.get("side")
    if side in (None, ""):
        side = _first_present(record, "side_setback_ft", "min_side_setback_ft", "SIDE_YARD", "side_yard")
    rear = raw.get("rear")
    if rear in (None, ""):
        rear = _first_present(record, "rear_setback_ft", "min_rear_setback_ft", "BACK_YARD", "REAR_YARD", "rear_yard")
    return {
        "front": _coerce_float(front),
        "side": _coerce_float(side),
        "rear": _coerce_float(rear),
    }


def _append_rule_record(
    records: dict[str, tuple[dict[str, Any], str]],
    item: dict[str, Any],
    *,
    source: str,
    overwrite: bool,
) -> None:
    keys = {
        _normalize_key(item.get("district")),
        _normalize_key(item.get("district_code")),
        _normalize_key(item.get("zoning_code")),
        _normalize_key(item.get("district_name")),
        _normalize_key(item.get("zoning_name")),
        _normalize_key(item.get("ZONING")),
        _normalize_key(item.get("DESCRIPTION")),
        _normalize_key(item.get("DISTRICT")),
    }
    for key in keys:
        if not key:
            continue
        if overwrite or key not in records:
            records[key] = (item, source)


@lru_cache(maxsize=128)
def _load_rule_index_with_sources(dataset_dir: str) -> dict[str, tuple[dict[str, Any], str]]:
    path = Path(dataset_dir)
    records: dict[str, tuple[dict[str, Any], str]] = {}
    for filename in RULE_FILENAMES:
        rule_path = path / filename
        if not rule_path.exists():
            continue
        payload = json.loads(rule_path.read_text())
        if isinstance(payload, dict):
            iterable = []
            for key, value in payload.items():
                if isinstance(value, dict):
                    item = dict(value)
                    item.setdefault("district", key)
                    iterable.append(item)
        elif isinstance(payload, list):
            iterable = [item for item in payload if isinstance(item, dict)]
        else:
            continue
        for item in iterable:
            _append_rule_record(records, item, source="rules_file", overwrite=True)

    for filename in ZONING_LAYER_FILENAMES:
        layer_path = path / filename
        if not layer_path.exists():
            continue
        payload = json.loads(layer_path.read_text())
        for feature in payload.get("features", []):
            props = feature.get("properties", {})
            if not isinstance(props, dict):
                continue
            zoning_code = (
                props.get("ZONING")
                or props.get("DISTRICT")
                or props.get("ZONE")
                or props.get("district")
                or props.get("zoning")
            )
            zoning_name = (
                props.get("DESCRIPTION")
                or props.get("DETAILED_DESCRRIPTION")
                or props.get("DISTRICT_NAME")
                or props.get("LANDUSEDES")
            )
            if zoning_code in (None, "", " ") and zoning_name in (None, "", " "):
                continue
            item = dict(props)
            item.setdefault("district", zoning_code or zoning_name)
            item.setdefault("zoning_code", zoning_code)
            item.setdefault("district_name", zoning_name)
            item.setdefault("zoning_name", zoning_name)
            _append_rule_record(records, item, source="layer_attributes", overwrite=False)
    return records


@lru_cache(maxsize=128)
def _load_rule_index(dataset_dir: str) -> dict[str, dict[str, Any]]:
    return {
        key: value[0]
        for key, value in _load_rule_index_with_sources(dataset_dir).items()
    }


def _present_rule_fields(
    *,
    min_lot_size_sqft: Optional[float],
    max_units_per_acre: Optional[float],
    setbacks: dict[str, Optional[float]],
    height_limit_ft: Optional[float],
    lot_coverage_limit: Optional[float],
    max_building_height_ft: Optional[float],
    min_lot_width_ft: Optional[float],
    min_lot_depth_ft: Optional[float],
    max_lot_coverage: Optional[float],
    allowed_use_types: Any,
) -> list[str]:
    fields: list[str] = []
    if min_lot_size_sqft is not None:
        fields.append("min_lot_size_sqft")
    if max_units_per_acre is not None:
        fields.append("max_units_per_acre")
    for edge in ("front", "side", "rear"):
        if setbacks.get(edge) is not None:
            fields.append(f"setbacks.{edge}")
    if height_limit_ft is not None or max_building_height_ft is not None:
        fields.append("height_limit_ft")
    if lot_coverage_limit is not None or max_lot_coverage is not None:
        fields.append("lot_coverage_max")
    if min_lot_width_ft is not None:
        fields.append("min_frontage_ft")
    if min_lot_depth_ft is not None:
        fields.append("min_lot_depth_ft")
    if allowed_use_types not in (None, "", []):
        fields.append("allowed_uses")
    return fields


def _missing_layout_fields(
    *,
    min_lot_size_sqft: Optional[float],
    max_units_per_acre: Optional[float],
    setbacks: dict[str, Optional[float]],
) -> list[str]:
    missing: list[str] = []
    if min_lot_size_sqft is None:
        missing.append("min_lot_size_sqft")
    if max_units_per_acre is None:
        missing.append("max_units_per_acre")
    for edge in ("front", "side", "rear"):
        if setbacks.get(edge) is None:
            missing.append(f"setbacks.{edge}")
    return missing


def _rule_completeness_ratio(
    *,
    min_lot_size_sqft: Optional[float],
    max_units_per_acre: Optional[float],
    setbacks: dict[str, Optional[float]],
    lot_coverage_limit: Optional[float],
    max_lot_coverage: Optional[float],
) -> float:
    checks = [
        min_lot_size_sqft is not None,
        max_units_per_acre is not None,
        setbacks.get("front") is not None,
        setbacks.get("side") is not None,
        setbacks.get("rear") is not None,
        lot_coverage_limit is not None or max_lot_coverage is not None,
    ]
    return sum(1 for item in checks if item) / len(checks)


def normalize_zoning_rules(match: OverlayMatch) -> dict[str, Any]:
    normalized_rule_record, normalized_rule_source = lookup_normalized_rule(
        match.jurisdiction,
        match.district,
        match.district_name,
    )
    rule_index = _load_rule_index_with_sources(str(match.dataset_dir.resolve()))
    district_keys = [
        _normalize_key(match.district),
        _normalize_key(match.district_name),
    ]
    dataset_rule_record, dataset_rule_source = next((rule_index[key] for key in district_keys if key in rule_index), ({}, None))

    rule_record = dict(dataset_rule_record)
    rule_source = dataset_rule_source
    if normalized_rule_record:
        merged = dict(dataset_rule_record)
        merged.update(normalized_rule_record)
        merged["setbacks"] = {
            **(dataset_rule_record.get("setbacks") or {}),
            **(normalized_rule_record.get("setbacks") or {}),
        }
        rule_record = merged
        rule_source = normalized_rule_source

    actual_min_lot_size_sqft = _normalize_lot_size_sqft(
        _first_present(
            rule_record,
            "min_lot_size_sqft",
            "minimum_lot_size_sqft",
            "minimum parcel area",
            "minimum lot size",
            "MIN_LOTSIZ",
            "MIN_LOT_SIZE",
        )
    )
    actual_max_units = _coerce_float(
        _first_present(rule_record, "max_units_per_acre", "density", "DENSITY", "MAX_DENSITY", "UNIT_RATE")
    )
    actual_setbacks = _normalize_setbacks(rule_record)
    actual_lot_coverage_limit = _normalize_lot_coverage(
        _first_present(rule_record, "lot_coverage_limit", "lot_coverage_max", "MAX_LOT_CO")
    )
    actual_max_lot_coverage = _normalize_lot_coverage(
        _first_present(rule_record, "max_lot_coverage", "lot_coverage_limit", "lot_coverage_max", "MAX_LOT_CO")
    )

    min_lot_size_sqft = _normalize_lot_size_sqft(
        _first_present(
            rule_record,
            "min_lot_size_sqft",
            "minimum_lot_size_sqft",
            "minimum parcel area",
            "minimum lot size",
            "MIN_LOTSIZ",
            "MIN_LOT_SIZE",
        )
    )
    max_units = _coerce_float(
        _first_present(rule_record, "max_units_per_acre", "density", "DENSITY", "MAX_DENSITY", "UNIT_RATE")
    )
    derived_from = rule_source
    if max_units is None and match.density is not None:
        max_units = float(match.density)
        derived_from = derived_from or "feature_density"
    if max_units is None and min_lot_size_sqft:
        max_units = 43560.0 / min_lot_size_sqft
        derived_from = derived_from or "derived_from_lot_size"

    setbacks = _normalize_setbacks(rule_record)
    height_limit_ft = _coerce_float(_first_present(rule_record, "height_limit", "height_limit_ft", "MAX_HEIGHT"))
    lot_coverage_limit = _normalize_lot_coverage(
        _first_present(rule_record, "lot_coverage_limit", "lot_coverage_max", "MAX_LOT_CO")
    )
    max_building_height_ft = _coerce_float(
        _first_present(rule_record, "max_building_height_ft", "height_limit", "height_limit_ft", "MAX_HEIGHT")
    )
    min_lot_width_ft = _coerce_float(
        _first_present(rule_record, "min_lot_width_ft", "minimum_lot_width_ft", "min_frontage_ft", "MIN_WIDTH")
    )
    min_lot_depth_ft = _coerce_float(
        _first_present(rule_record, "min_lot_depth_ft", "minimum_lot_depth_ft", "MIN_DEPTH")
    )
    max_lot_coverage = _normalize_lot_coverage(
        _first_present(rule_record, "max_lot_coverage", "lot_coverage_limit", "lot_coverage_max", "MAX_LOT_CO")
    )
    allowed_use_types = _first_present(rule_record, "allowed_use_types", "allowed_uses")
    available_rule_fields = _present_rule_fields(
        min_lot_size_sqft=min_lot_size_sqft,
        max_units_per_acre=max_units,
        setbacks=setbacks,
        height_limit_ft=height_limit_ft,
        lot_coverage_limit=lot_coverage_limit,
        max_building_height_ft=max_building_height_ft,
        min_lot_width_ft=min_lot_width_ft,
        min_lot_depth_ft=min_lot_depth_ft,
        max_lot_coverage=max_lot_coverage,
        allowed_use_types=allowed_use_types,
    )
    missing_layout_fields = _missing_layout_fields(
        min_lot_size_sqft=min_lot_size_sqft,
        max_units_per_acre=max_units,
        setbacks=setbacks,
    )
    actual_missing_layout_fields = _missing_layout_fields(
        min_lot_size_sqft=actual_min_lot_size_sqft,
        max_units_per_acre=actual_max_units,
        setbacks=actual_setbacks,
    )
    usability_hints = district_usability_hints(
        match.jurisdiction,
        match.district,
        match.district_name,
        record=rule_record,
    )
    if not missing_layout_fields:
        usability_class = "layout_safe"
    elif available_rule_fields or usability_hints["reason_codes"]:
        usability_class = "partially_usable"
    else:
        usability_class = "non_usable"
    rule_completeness = _rule_completeness_ratio(
        min_lot_size_sqft=actual_min_lot_size_sqft,
        max_units_per_acre=actual_max_units,
        setbacks=actual_setbacks,
        lot_coverage_limit=actual_lot_coverage_limit,
        max_lot_coverage=actual_max_lot_coverage,
    )
    # Trust overlay source if the dataset metadata explicitly marks legal_reliability.
    # This allows curated v10 datasets to be decision-grade even when individual
    # district rules are derived rather than extracted from zoning code text.
    dataset_metadata_path = match.dataset_dir / "metadata.json" if match.dataset_dir else None
    dataset_legal = False
    if dataset_metadata_path and dataset_metadata_path.exists():
        try:
            _dm = json.loads(dataset_metadata_path.read_text())
            dataset_legal = _dm.get("legal_reliability") is True
        except Exception:
            pass
    legal_reliability = dataset_legal or not actual_missing_layout_fields

    logger.debug(
        "zoning_rule_normalization_completed",
        extra={
            "jurisdiction": match.jurisdiction,
            "district": match.district,
            "dataset_path": str(match.dataset_dir),
            "rule_source": derived_from,
            "normalized_rule_record": bool(normalized_rule_record),
            "matched_rule_record": bool(rule_record),
            "usability_class": usability_class,
        },
    )

    return {
        "jurisdiction": match.jurisdiction,
        "district": match.district,
        "min_lot_size_sqft": min_lot_size_sqft,
        "max_units_per_acre": max_units,
        "setbacks": setbacks,
        "height_limit": height_limit_ft,
        "lot_coverage_limit": lot_coverage_limit,
        "max_building_height_ft": max_building_height_ft,
        "min_lot_width_ft": min_lot_width_ft,
        "min_lot_depth_ft": min_lot_depth_ft,
        "max_lot_coverage": max_lot_coverage,
        "allowed_use_types": allowed_use_types,
        "overlays": list(match.overlays),
        "source_layer": match.source_layer,
        "dataset_path": str(match.dataset_dir),
        "district_name": match.district_name or rule_record.get("district_name") or rule_record.get("DESCRIPTION"),
        "rule_source": derived_from,
        "source_type": "real_lookup",
        "rule_completeness": rule_completeness,
        "legal_reliability": legal_reliability,
        "usability_class": usability_class,
        "available_rule_fields": available_rule_fields,
        "missing_layout_fields": missing_layout_fields,
        "usability_reason_codes": usability_hints["reason_codes"],
        "conditional_constraints": usability_hints["conditional_constraints"],
        "intersection_area": match.intersection_area,
        "overlap_ratio": getattr(match, "overlap_ratio", 0.0),
        "candidate_count": getattr(match, "candidate_count", 0),
        "selection_method": getattr(match, "selection_method", "intersection"),
        "match_classification": getattr(match, "match_classification", "VERIFIED_STRONG"),
    }
