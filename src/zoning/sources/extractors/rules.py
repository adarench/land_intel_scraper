import re
from typing import Optional

from zoning.sources.extractors.base import ExtractedFact


DISTRICT_RE = re.compile(r"\b([A-Z]{1,4}-\d{0,2})\b\s*[-:]\s*([A-Za-z][A-Za-z /-]+)")
ZONE_DECL_RE = re.compile(
    r"(?:Zone Designation\s*\|[\s\S]{0,100})?\bZone:\s*(?P<code>[A-Z]{1,3}\d{0,2})\.\s*The\s+(?P=code)\s+zone\s+is\s+for\s+(?P<desc>.+?)(?:\.|\n)",
    re.I,
)
ZONE_CODE_LINE_RE = re.compile(r"^(?P<code>(?:[A-Z]{1,3}\d{0,2})(?:,\s*[A-Z]{1,3}\d{0,2})*)\s*\|$", re.M)
HEIGHT_RE = re.compile(r"max(?:imum)? height\s*(?:of|is)?\s*(\d+(?:\.\d+)?)\s*(feet|ft)\b", re.I)
USE_RE = re.compile(r"\b(townhome|single-family detached|duplex|multifamily|apartment|adu|accessory dwelling|mixed use|cottage housing|manufactured home|cluster development|pud)\b", re.I)
PERMISSION_LINE_RE = re.compile(
    r"(?P<use>townhome|single-family detached|duplex|multifamily|apartment|adu|accessory dwelling|mixed use|cottage housing|manufactured home|cluster development|pud)"
    r".{0,40}?\b(?P<permission>permitted|allowed by right|conditional use|conditionally permitted|prohibited|not permitted|accessory use|temporary use)\b",
    re.I,
)
SETBACK_RE = re.compile(
    r"(?P<kind>front|side|rear)\s+setback\s*(?:shall be|is|of|:)?\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>feet|foot|ft)",
    re.I,
)
DENSITY_RE = re.compile(
    r"(?:max(?:imum)?|minimum)?\s*density\s*(?:shall be|is|of|:)?\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>dwelling units per acre|du/ac|units per acre)",
    re.I,
)
PARKING_RE = re.compile(
    r"parking\s*(?:requirement|requirements)?\s*(?:shall be|is|of|:)?\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>spaces?|stalls?)\s*(?:per\s*(?P<per>dwelling unit|unit|bedroom))?",
    re.I,
)
LOT_SIZE_RE = re.compile(
    r"minimum\s+lot\s+size\s*(?:shall be|is|of|:)?\s*(?P<value>\d+(?:,\d{3})*(?:\.\d+)?)\s*(?P<unit>square feet|sq\.?\s*ft\.?|acres?)",
    re.I,
)
LOT_WIDTH_RE = re.compile(
    r"minimum\s+lot\s+width\s*(?:shall be|is|of|:)?\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>feet|foot|ft)",
    re.I,
)
LOT_COVERAGE_RE = re.compile(
    r"(?:max(?:imum)?\s+)?lot\s+coverage\s*(?:shall be|is|of|:)?\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>%|percent)",
    re.I,
)
OPEN_SPACE_RE = re.compile(
    r"open\s+space\s*(?:requirement)?\s*(?:shall be|is|of|:)?\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>%|percent|acres?|square feet|sq\.?\s*ft\.?)",
    re.I,
)
APPROVAL_RE = re.compile(
    r"\b(?P<approval>conditional use permit|design review|planning commission|city council|public hearing|administrative approval|rezone|annexation|planned unit development|pud)\b"
    r".{0,40}?\b(?P<trigger>required|approval required|shall review|must approve|shall approve|hearing required)\b",
    re.I,
)
OVERLAY_RE = re.compile(
    r"\b(?P<name>[A-Z][A-Za-z0-9/&\-\s]{2,80}?\s+overlay(?:\s+(?:zone|district))?)\b",
    re.I,
)

PERMISSION_MAP = {
    "permitted": "permitted",
    "allowed by right": "permitted",
    "conditional use": "conditional",
    "conditionally permitted": "conditional",
    "prohibited": "prohibited",
    "not permitted": "prohibited",
    "accessory use": "accessory",
    "temporary use": "temporary",
}

APPROVAL_MAP = {
    "conditional use permit": "conditional_use",
    "design review": "design_review",
    "planning commission": "planning_commission",
    "city council": "city_council",
    "public hearing": "public_hearing",
    "administrative approval": "administrative",
    "rezone": "rezone",
    "annexation": "annexation",
    "planned unit development": "pud",
    "pud": "pud",
}


def extract_facts(section_text: str, citation_label: Optional[str] = None) -> list[ExtractedFact]:
    facts: list[ExtractedFact] = []
    for match in DISTRICT_RE.finditer(section_text):
        facts.append(
            ExtractedFact(
                entity_type="zoning_district",
                payload={"code": match.group(1), "name": match.group(2).strip()},
                quote_text=match.group(0),
                citation_label=citation_label,
                confidence=0.65,
            )
        )
    for match in ZONE_DECL_RE.finditer(section_text):
        facts.append(
            ExtractedFact(
                entity_type="zoning_district",
                payload={"code": match.group("code").upper(), "name": match.group("desc").strip()},
                quote_text=match.group(0),
                citation_label=citation_label,
                confidence=0.8,
            )
        )
    for match in ZONE_CODE_LINE_RE.finditer(section_text):
        for code in [item.strip().upper() for item in match.group("code").split(",")]:
            facts.append(
                ExtractedFact(
                    entity_type="zoning_district",
                    payload={"code": code, "name": code},
                    quote_text=match.group(0),
                    citation_label=citation_label,
                    confidence=0.45,
                )
            )
    seen_overlays: set[str] = set()
    for match in OVERLAY_RE.finditer(section_text):
        name = " ".join(match.group("name").split())
        normalized = name.lower()
        if normalized in seen_overlays:
            continue
        seen_overlays.add(normalized)
        code_match = re.search(r"\b([A-Z]{1,4}-?\d{0,2})\b", name)
        facts.append(
            ExtractedFact(
                entity_type="zoning_overlay",
                payload={"code": code_match.group(1) if code_match else None, "name": name},
                quote_text=match.group(0),
                citation_label=citation_label,
                confidence=0.55,
            )
        )
    for match in LOT_SIZE_RE.finditer(section_text):
        facts.append(_standard_fact("min_lot_size", match.group("value"), match.group("unit"), match.group(0), citation_label, 0.65))
    for match in LOT_WIDTH_RE.finditer(section_text):
        facts.append(_standard_fact("min_lot_width", match.group("value"), match.group("unit"), match.group(0), citation_label, 0.65))
    for match in SETBACK_RE.finditer(section_text):
        facts.append(_standard_fact(f"min_{match.group('kind').lower()}_setback", match.group("value"), match.group("unit"), match.group(0), citation_label, 0.65))
    for match in HEIGHT_RE.finditer(section_text):
        facts.append(_standard_fact("max_height", match.group(1), match.group(2), match.group(0), citation_label, 0.6))
    for match in DENSITY_RE.finditer(section_text):
        facts.append(_standard_fact("max_density", match.group("value"), match.group("unit"), match.group(0), citation_label, 0.65))
    for match in LOT_COVERAGE_RE.finditer(section_text):
        facts.append(_standard_fact("max_lot_coverage", match.group("value"), match.group("unit"), match.group(0), citation_label, 0.65))
    for match in OPEN_SPACE_RE.finditer(section_text):
        facts.append(_standard_fact("open_space_requirement", match.group("value"), match.group("unit"), match.group(0), citation_label, 0.6))
    for match in PARKING_RE.finditer(section_text):
        payload = {
            "standard_type": "parking_requirement",
            "value_numeric": float(match.group("value")),
            "unit": match.group("unit"),
            "value_text": match.group(0),
            "conditions_text": f"per {match.group('per')}" if match.group("per") else None,
        }
        facts.append(
            ExtractedFact(
                entity_type="development_standard",
                payload=payload,
                quote_text=match.group(0),
                citation_label=citation_label,
                confidence=0.65,
            )
        )
    matched_uses = set()
    for match in PERMISSION_LINE_RE.finditer(section_text):
        normalized_use = match.group("use").lower()
        matched_uses.add((normalized_use, match.start()))
        facts.append(
            ExtractedFact(
                entity_type="land_use_permission",
                payload={
                    "land_use_normalized": normalized_use,
                    "permission_type": PERMISSION_MAP[match.group("permission").lower()],
                    "conditions_text": match.group(0),
                },
                quote_text=match.group(0),
                citation_label=citation_label,
                confidence=0.7,
            )
        )
    for match in USE_RE.finditer(section_text):
        normalized_use = match.group(1).lower()
        if (normalized_use, match.start()) in matched_uses:
            continue
        facts.append(
            ExtractedFact(
                entity_type="land_use_permission",
                payload={"land_use_normalized": normalized_use, "permission_type": "unknown"},
                quote_text=match.group(0),
                citation_label=citation_label,
                confidence=0.4,
            )
        )
    for match in APPROVAL_RE.finditer(section_text):
        label = match.group("approval").lower()
        facts.append(
            ExtractedFact(
                entity_type="approval_path",
                payload={
                    "approval_type": APPROVAL_MAP[label],
                    "notes": match.group(0),
                },
                quote_text=match.group(0),
                citation_label=citation_label,
                confidence=0.7,
            )
        )
    return facts


def _standard_fact(standard_type: str, value: str, unit: str, quote_text: str, citation_label: Optional[str], confidence: float) -> ExtractedFact:
    return ExtractedFact(
        entity_type="development_standard",
        payload={
            "standard_type": standard_type,
            "value_numeric": float(value.replace(",", "")),
            "unit": unit,
            "value_text": quote_text,
        },
        quote_text=quote_text,
        citation_label=citation_label,
        confidence=confidence,
    )
