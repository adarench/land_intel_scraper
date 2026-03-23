"""Municipal-code-backed zoning rule discovery and normalized rule storage."""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Optional

from bs4 import BeautifulSoup

try:
    import pdfplumber
except Exception:  # pragma: no cover - optional dependency guard
    pdfplumber = None

try:
    import fitz
except Exception:  # pragma: no cover - optional dependency guard
    fitz = None


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
PRIORITY_DATA_ROOT = PACKAGE_ROOT / "zoning_data_priority_v4"
NORMALIZED_RULES_ROOT = PACKAGE_ROOT / "data" / "normalized_rules"
logger = logging.getLogger(__name__)

_DISTRICT_PATTERN = re.compile(
    r"\b(((?=[A-Z0-9-]*\d)[A-Z]{1,4}(?:-[A-Z0-9]{1,6})*)|[A-Z]{1,4}\d)\b(?:\s+[-:])?\s+(?:residential|commercial|industrial|mixed use|mixed-use|development standards|district)\b",
    re.IGNORECASE,
)
_FIELD_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "min_lot_size_sqft": (
        re.compile(r"(?:minimum lot area|minimum lot size|minimum parcel size|minimum parcel area)\D{0,20}(\d[\d,\.]*)\s*(sq\.?\s*ft|square feet|acres?|ac)?", re.IGNORECASE),
    ),
    "max_units_per_acre": (
        re.compile(r"(?:maximum density|density|maximum dwelling units per acre|dwelling units per acre|units per acre)\D{0,20}(\d[\d,\.]*)", re.IGNORECASE),
    ),
    "front_setback": (
        re.compile(r"(?:front yard setback|front setback|minimum front yard)\D{0,20}(\d[\d,\.]*)\s*(ft|feet)?", re.IGNORECASE),
    ),
    "side_setback": (
        re.compile(r"(?:side yard setback|side setback|minimum side yard)\D{0,20}(\d[\d,\.]*)\s*(ft|feet)?", re.IGNORECASE),
    ),
    "rear_setback": (
        re.compile(r"(?:rear yard setback|rear setback|minimum rear yard)\D{0,20}(\d[\d,\.]*)\s*(ft|feet)?", re.IGNORECASE),
    ),
    "max_building_height_ft": (
        re.compile(r"(?:maximum building height|maximum height|building height)\D{0,20}(\d[\d,\.]*)\s*(ft|feet)?", re.IGNORECASE),
    ),
    "max_lot_coverage": (
        re.compile(r"(?:maximum lot coverage|maximum building coverage|lot coverage)\D{0,20}(\d[\d,\.]*)\s*(%|percent)?", re.IGNORECASE),
    ),
}
_PARTIALLY_USABLE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^MU-\d+$", re.IGNORECASE), "mixed_use_district_has_form_or_use_conditionals"),
    (re.compile(r"^D-\d+$", re.IGNORECASE), "downtown_district_has_form_or_subarea_conditionals"),
    (re.compile(r"^PL(?:-\d+)?$", re.IGNORECASE), "planned_district_requires_plan_specific_standards"),
    (re.compile(r"^FB-[A-Z0-9-]+$", re.IGNORECASE), "form_based_district_requires_building_form_rules"),
    (re.compile(r"^GMU$", re.IGNORECASE), "mixed_use_district_has_form_or_use_conditionals"),
    (re.compile(r"^(BP|RP|UI)$", re.IGNORECASE), "district_uses_specialized_non_residential_standards"),
)


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")


def _normalize_key(value: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").strip().lower())


def _coerce_float(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"-?\d+(?:\.\d+)?", str(value))
    return float(match.group()) if match else None


def _normalize_area_sqft(value: Any, unit: Optional[str] = None) -> Optional[float]:
    numeric = _coerce_float(value)
    if numeric is None:
        return None
    unit_text = (unit or str(value)).lower()
    if "acre" in unit_text or re.search(r"\bac\b", unit_text):
        return numeric * 43560.0
    return numeric


def _normalize_ratio(value: Any, unit: Optional[str] = None) -> Optional[float]:
    numeric = _coerce_float(value)
    if numeric is None:
        return None
    unit_text = (unit or str(value)).lower()
    if "%" in unit_text or "percent" in unit_text or (numeric > 1 and numeric <= 100):
        return numeric / 100.0
    return numeric


def _default_rule_template(district: str) -> dict[str, Any]:
    return {
        "district": district,
        "min_lot_size_sqft": None,
        "max_units_per_acre": None,
        "setbacks": {"front": None, "side": None, "rear": None},
        "max_building_height_ft": None,
        "min_lot_width_ft": None,
        "min_lot_depth_ft": None,
        "max_lot_coverage": None,
        "allowed_use_types": None,
        "source_documents": [],
    }


def extract_text_from_document(path: Path) -> str:
    if path.suffix.lower() == ".html":
        soup = BeautifulSoup(path.read_text(errors="ignore"), "html.parser")
        return "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())
    if path.suffix.lower() == ".pdf":
        if pdfplumber is not None:
            with pdfplumber.open(path) as pdf:
                text = "\n".join((page.extract_text() or "") for page in pdf.pages)
                if text.strip():
                    return text
        if fitz is not None:
            doc = fitz.open(path)
            return "\n".join(page.get_text() for page in doc)
    return path.read_text(errors="ignore")


def discover_code_documents(
    jurisdiction_slug: str,
    *,
    priority_root: Optional[Path] = None,
) -> list[Path]:
    priority_root = priority_root or PRIORITY_DATA_ROOT
    dataset_path = priority_root / jurisdiction_slug / "datasets.json"
    if not dataset_path.exists():
        return []
    payload = json.loads(dataset_path.read_text())
    documents: list[Path] = []
    for item in payload.get("datasets", []):
        source_url = str(item.get("source_url") or "").lower()
        path_value = item.get("path")
        if not path_value:
            continue
        if item.get("format") not in {"HTML", "PDF"}:
            continue
        if "municipal-code" not in source_url and "municipal_code" not in source_url and "development-code" not in source_url and "zoning ordinance" not in str(item.get("name", "")).lower():
            continue
        document_path = PACKAGE_ROOT / path_value
        if document_path.exists():
            documents.append(document_path)
    return documents


def _extract_district_codes(text: str) -> list[str]:
    candidates: list[str] = []
    for match in _DISTRICT_PATTERN.finditer(text):
        candidate = re.sub(r"\s+", " ", match.group(1).strip()).upper().replace(" ", "-")
        if len(candidate) > 24:
            continue
        if not re.search(r"[A-Z]", candidate):
            continue
        if candidate not in candidates:
            candidates.append(candidate)
    return candidates


def _section_for_district(text: str, district: str) -> str:
    district_patterns = [
        re.compile(rf"\b{re.escape(district)}\b", re.IGNORECASE),
        re.compile(rf"\b{re.escape(district.replace('-', ' '))}\b", re.IGNORECASE),
    ]
    for pattern in district_patterns:
        match = pattern.search(text)
        if not match:
            continue
        start = max(0, match.start() - 200)
        end = min(len(text), match.end() + 2500)
        return text[start:end]
    return text


def _extract_rules_from_text(text: str, district: str) -> dict[str, Any]:
    section = _section_for_district(text, district)
    rule = _default_rule_template(district)
    for field, patterns in _FIELD_PATTERNS.items():
        for pattern in patterns:
            match = pattern.search(section)
            if not match:
                continue
            value = match.group(1)
            unit = match.group(2) if match.lastindex and match.lastindex > 1 else None
            if field == "min_lot_size_sqft":
                rule[field] = _normalize_area_sqft(value, unit)
            elif field == "max_lot_coverage":
                rule[field] = _normalize_ratio(value, unit)
            elif field == "front_setback":
                rule["setbacks"]["front"] = _coerce_float(value)
            elif field == "side_setback":
                rule["setbacks"]["side"] = _coerce_float(value)
            elif field == "rear_setback":
                rule["setbacks"]["rear"] = _coerce_float(value)
            else:
                rule[field] = _coerce_float(value)
            break
    return rule


def extract_rules_from_documents(
    jurisdiction_slug: str,
    *,
    priority_root: Optional[Path] = None,
) -> dict[str, dict[str, Any]]:
    priority_root = priority_root or PRIORITY_DATA_ROOT
    rules: dict[str, dict[str, Any]] = {}
    for document_path in discover_code_documents(jurisdiction_slug, priority_root=priority_root):
        text = extract_text_from_document(document_path)
        for district in _extract_district_codes(text):
            extracted = _extract_rules_from_text(text, district)
            if not any(
                extracted[key] is not None
                for key in ("min_lot_size_sqft", "max_units_per_acre", "max_building_height_ft", "max_lot_coverage")
            ) and not any(value is not None for value in extracted["setbacks"].values()):
                continue
            current = rules.setdefault(district, _default_rule_template(district))
            for key, value in extracted.items():
                if key == "setbacks":
                    for edge, edge_value in value.items():
                        if current["setbacks"][edge] is None and edge_value is not None:
                            current["setbacks"][edge] = edge_value
                    continue
                if key == "source_documents":
                    continue
                if current.get(key) is None and value is not None:
                    current[key] = value
            if str(document_path) not in current["source_documents"]:
                current["source_documents"].append(str(document_path))
    return rules


def write_normalized_rules(
    jurisdiction_slug: str,
    rules_by_district: dict[str, dict[str, Any]],
    *,
    normalized_rules_root: Optional[Path] = None,
    jurisdiction_name: Optional[str] = None,
) -> Path:
    normalized_rules_root = normalized_rules_root or NORMALIZED_RULES_ROOT
    normalized_rules_root.mkdir(parents=True, exist_ok=True)
    payload = {
        "jurisdiction": jurisdiction_name or jurisdiction_slug.replace("-", " ").title(),
        "jurisdiction_slug": jurisdiction_slug,
        "districts": rules_by_district,
    }
    output_path = normalized_rules_root / f"{jurisdiction_slug}.json"
    output_path.write_text(json.dumps(payload, indent=2, sort_keys=True))
    return output_path


@lru_cache(maxsize=64)
def _load_normalized_rules_document(path: str) -> dict[str, Any]:
    return json.loads(Path(path).read_text())


def _index_record_keys(record: dict[str, Any]) -> Iterable[str]:
    keys = [
        record.get("district"),
        record.get("district_code"),
        record.get("district_name"),
    ]
    keys.extend(record.get("aliases") or [])
    for key in keys:
        normalized = _normalize_key(str(key)) if key not in (None, "") else ""
        if normalized:
            yield normalized


@lru_cache(maxsize=128)
def _load_normalized_rule_index(root_dir: str, jurisdiction_slug: str) -> dict[str, dict[str, Any]]:
    rules_path = Path(root_dir) / f"{jurisdiction_slug}.json"
    if not rules_path.exists():
        return {}
    payload = _load_normalized_rules_document(str(rules_path.resolve()))
    records: dict[str, dict[str, Any]] = {}
    districts = payload.get("districts", {})
    if isinstance(districts, dict):
        iterable = []
        for key, value in districts.items():
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault("district", key)
                iterable.append(item)
    elif isinstance(districts, list):
        iterable = [item for item in districts if isinstance(item, dict)]
    else:
        iterable = []
    for item in iterable:
        for key in _index_record_keys(item):
            records[key] = item
    return records


def normalized_rules_for_jurisdiction(
    jurisdiction: str,
    *,
    normalized_rules_root: Optional[Path] = None,
) -> dict[str, dict[str, Any]]:
    normalized_rules_root = normalized_rules_root or NORMALIZED_RULES_ROOT
    slug = _slugify(jurisdiction)
    return _load_normalized_rule_index(str(normalized_rules_root.resolve()), slug)


def lookup_normalized_rule(
    jurisdiction: str,
    district: str,
    district_name: Optional[str] = None,
    *,
    normalized_rules_root: Optional[Path] = None,
) -> tuple[dict[str, Any], Optional[str]]:
    normalized_rules_root = normalized_rules_root or NORMALIZED_RULES_ROOT
    index = normalized_rules_for_jurisdiction(jurisdiction, normalized_rules_root=normalized_rules_root)
    for key in (_normalize_key(district), _normalize_key(district_name)):
        if key and key in index:
            return dict(index[key]), "normalized_rules"
    return {}, None


def canonicalize_district(
    jurisdiction: str,
    district: str,
    *,
    normalized_rules_root: Optional[Path] = None,
) -> str:
    normalized_rules_root = normalized_rules_root or NORMALIZED_RULES_ROOT
    record, _ = lookup_normalized_rule(jurisdiction, district, normalized_rules_root=normalized_rules_root)
    if record.get("district"):
        return str(record["district"])
    return district


def district_usability_hints(
    jurisdiction: str,
    district: str,
    district_name: Optional[str] = None,
    *,
    record: Optional[dict[str, Any]] = None,
) -> dict[str, list[str]]:
    """Return deterministic usability hints for districts that are real but conditional."""

    del jurisdiction
    reasons: list[str] = []
    notes: list[str] = []
    label = (district or "").strip().upper()
    display_name = (district_name or "").strip()

    for pattern, reason in _PARTIALLY_USABLE_PATTERNS:
        if pattern.match(label):
            reasons.append(reason)

    if display_name:
        lowered_name = display_name.lower()
        if "mixed use" in lowered_name and "mixed_use_district_has_form_or_use_conditionals" not in reasons:
            reasons.append("mixed_use_district_has_form_or_use_conditionals")
        if "downtown" in lowered_name and "downtown_district_has_form_or_subarea_conditionals" not in reasons:
            reasons.append("downtown_district_has_form_or_subarea_conditionals")
        if "form-based" in lowered_name and "form_based_district_requires_building_form_rules" not in reasons:
            reasons.append("form_based_district_requires_building_form_rules")

    record = record or {}
    for key in ("conditional_constraints", "conditional_rules", "special_notes"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            notes.append(value.strip())
        elif isinstance(value, list):
            notes.extend(str(item).strip() for item in value if str(item).strip())

    notes = list(dict.fromkeys(notes))
    reasons = list(dict.fromkeys(reasons))
    return {"reason_codes": reasons, "conditional_constraints": notes}
