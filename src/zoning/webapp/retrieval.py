from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import func, or_, select

from zoning.models import (
    ApprovalPath,
    Artifact,
    Citation,
    DevelopmentStandard,
    Document,
    DocumentSection,
    Jurisdiction,
    LandUsePermission,
    Source,
    ZoningDistrict,
)


STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "be",
    "by",
    "for",
    "from",
    "here",
    "how",
    "i",
    "if",
    "in",
    "is",
    "it",
    "me",
    "of",
    "on",
    "or",
    "that",
    "the",
    "there",
    "this",
    "to",
    "us",
    "what",
    "where",
    "which",
}

TERM_EXPANSIONS = {
    "townhomes": ["townhome", "townhomes"],
    "multifamily": ["multifamily", "multi-family", "apartment"],
    "apartments": ["apartment", "apartments", "multifamily"],
    "adu": ["adu", "accessory dwelling", "accessory dwelling unit"],
    "parking": ["parking", "spaces", "stalls"],
    "setbacks": ["setback", "front setback", "side setback", "rear setback"],
    "height": ["height", "max height"],
    "density": ["density", "dwelling units per acre", "du/ac"],
    "district": ["district", "zone", "zoning district"],
    "approval": ["approval", "conditional use", "planning commission", "city council", "public hearing"],
    "townhouse": ["townhouse", "townhome"],
}


@dataclass
class EvidenceItem:
    evidence_id: str
    entity_type: str
    score: float
    jurisdiction: str
    document_title: str
    section_heading: Optional[str]
    citation_label: Optional[str]
    quote_text: str
    source_url: Optional[str]
    page_number: Optional[int]
    fact_label: str
    fact_value: Optional[str]
    fact_confidence: Optional[float]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class QueryResult:
    question: str
    jurisdiction: Optional[Dict[str, Any]]
    answer_markdown: str
    answer_mode: str
    evidence: List[EvidenceItem]
    stats: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "question": self.question,
            "jurisdiction": self.jurisdiction,
            "answer_markdown": self.answer_markdown,
            "answer_mode": self.answer_mode,
            "evidence": [item.to_dict() for item in self.evidence],
            "stats": self.stats,
        }


def list_jurisdictions(session) -> List[Dict[str, Any]]:
    rows = list(session.scalars(select(Jurisdiction).where(Jurisdiction.active.is_(True)).order_by(Jurisdiction.name)))
    payload = []
    for row in rows:
        payload.append(
            {
                "slug": row.slug,
                "name": row.name,
                "type": row.type,
                "county_name": row.county_name,
            }
        )
    return payload


def get_app_stats(session) -> Dict[str, Any]:
    return {
        "jurisdictions": session.scalar(select(func.count(Jurisdiction.id)).where(Jurisdiction.active.is_(True))) or 0,
        "documents": session.scalar(select(func.count(Document.id))) or 0,
        "districts": session.scalar(select(func.count(ZoningDistrict.id))) or 0,
        "standards": session.scalar(select(func.count(DevelopmentStandard.id))) or 0,
        "permissions": session.scalar(select(func.count(LandUsePermission.id))) or 0,
        "approval_paths": session.scalar(select(func.count(ApprovalPath.id))) or 0,
    }


def run_query(session, question: str, jurisdiction_slug: Optional[str] = None) -> QueryResult:
    jurisdiction = None
    jurisdiction_row = None
    if jurisdiction_slug:
        jurisdiction_row = session.scalar(select(Jurisdiction).where(Jurisdiction.slug == jurisdiction_slug))
    if not jurisdiction_row:
        jurisdiction_row = infer_jurisdiction_from_question(session, question)
    if jurisdiction_row:
        jurisdiction = {
            "slug": jurisdiction_row.slug,
            "name": jurisdiction_row.name,
            "type": jurisdiction_row.type,
            "county_name": jurisdiction_row.county_name,
        }

    terms = expand_terms(tokenize(question))
    evidence = retrieve_evidence(session, terms, jurisdiction_row.id if jurisdiction_row else None)
    answer = build_extractive_answer(question, evidence, jurisdiction)
    return QueryResult(
        question=question,
        jurisdiction=jurisdiction,
        answer_markdown=answer,
        answer_mode="extractive",
        evidence=evidence,
        stats={
            "evidence_count": len(evidence),
            "jurisdiction_filter": jurisdiction_row.slug if jurisdiction_row else None,
            "terms": terms,
        },
    )


def infer_jurisdiction_from_question(session, question: str) -> Optional[Jurisdiction]:
    haystack = " ".join(question.lower().split())
    rows = list(session.scalars(select(Jurisdiction).where(Jurisdiction.active.is_(True))))
    best = None
    best_score = 0
    for row in rows:
        name = (row.name or "").lower()
        slug_text = (row.slug or "").replace("-", " ").lower()
        score = 0
        if name and name in haystack:
            score = max(score, len(name))
        if slug_text and slug_text in haystack:
            score = max(score, len(slug_text))
        if row.type and name and f"{name} {row.type.lower()}" in haystack:
            score += 3
        if score > best_score:
            best = row
            best_score = score
    return best


def tokenize(question: str) -> List[str]:
    return [token for token in re.findall(r"[a-z0-9]+", question.lower()) if len(token) > 2 and token not in STOPWORDS]


def expand_terms(tokens: Iterable[str]) -> List[str]:
    expanded = []
    seen = set()
    for token in tokens:
        for item in TERM_EXPANSIONS.get(token, [token]):
            if item not in seen:
                seen.add(item)
                expanded.append(item)
    return expanded


def retrieve_evidence(session, terms: List[str], jurisdiction_id: Optional[int]) -> List[EvidenceItem]:
    evidence: List[EvidenceItem] = []
    evidence.extend(_search_permissions(session, terms, jurisdiction_id))
    evidence.extend(_search_standards(session, terms, jurisdiction_id))
    evidence.extend(_search_approval_paths(session, terms, jurisdiction_id))
    evidence.extend(_search_districts(session, terms, jurisdiction_id))
    evidence.extend(_search_sections(session, terms, jurisdiction_id))
    deduped: List[EvidenceItem] = []
    seen = set()
    for item in sorted(evidence, key=lambda row: row.score, reverse=True):
        key = (item.entity_type, item.document_title, item.quote_text[:140], item.citation_label)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    for index, item in enumerate(deduped[:12], start=1):
        item.evidence_id = f"E{index}"
    return deduped[:12]


def build_extractive_answer(question: str, evidence: List[EvidenceItem], jurisdiction: Optional[Dict[str, Any]]) -> str:
    if not evidence:
        scope = jurisdiction["name"] if jurisdiction else "the current statewide corpus"
        return (
            f"No sufficiently relevant evidence was found in {scope} for this question.\n\n"
            "Try narrowing the jurisdiction, or ask about land uses, approvals, zoning districts, setbacks, parking, density, or maps."
        )

    intro = []
    if jurisdiction:
        intro.append(f"Jurisdiction: **{jurisdiction['name']}**")
    intro.append("Answer generated from stored evidence only. Inline citations reference the evidence cards below.")

    grouped = defaultdict(list)
    for item in evidence:
        grouped[item.entity_type].append(item)

    lines = ["\n".join(intro), ""]
    if grouped["land_use_permission"]:
        lines.append("Most relevant land-use signals:")
        for item in grouped["land_use_permission"][:4]:
            value = item.fact_value or "unknown"
            lines.append(f"- `{item.fact_label}` -> `{value}` [{item.evidence_id}]")
        lines.append("")
    if grouped["development_standard"]:
        lines.append("Most relevant development standards:")
        for item in grouped["development_standard"][:4]:
            value = item.fact_value or item.quote_text
            lines.append(f"- `{item.fact_label}` -> `{value}` [{item.evidence_id}]")
        lines.append("")
    if grouped["approval_path"]:
        lines.append("Most relevant approval path signals:")
        for item in grouped["approval_path"][:4]:
            value = item.fact_value or item.quote_text
            lines.append(f"- `{item.fact_label}` -> `{value}` [{item.evidence_id}]")
        lines.append("")
    if grouped["zoning_district"]:
        lines.append("Most relevant zoning district signals:")
        for item in grouped["zoning_district"][:4]:
            value = item.fact_value or item.quote_text
            lines.append(f"- `{item.fact_label}` -> `{value}` [{item.evidence_id}]")
        lines.append("")
    lines.append("Top supporting excerpts:")
    for item in evidence[:4]:
        excerpt = _clip(item.quote_text, 220)
        lines.append(f"- [{item.evidence_id}] {excerpt}")
    lines.append("")
    lines.append(f"Question: _{question.strip()}_")
    return "\n".join(lines)


def _search_permissions(session, terms: List[str], jurisdiction_id: Optional[int]) -> List[EvidenceItem]:
    rows = list(session.scalars(select(LandUsePermission).where(*_jurisdiction_clause(LandUsePermission.jurisdiction_id, jurisdiction_id))))
    results = []
    for row in rows:
        searchable = " ".join(
            part
            for part in [row.land_use_normalized, row.local_land_use_label, row.permission_type, row.conditions_text]
            if part
        )
        score = _score(searchable, terms)
        if score <= 0:
            continue
        results.append(_evidence_from_fact(session, "land_use_permission", row.id, row.source_document_id, row.source_section_id, score, row.land_use_normalized, row.permission_type, row.confidence))
    return [item for item in results if item]


def _search_standards(session, terms: List[str], jurisdiction_id: Optional[int]) -> List[EvidenceItem]:
    rows = list(session.scalars(select(DevelopmentStandard).where(*_jurisdiction_clause(DevelopmentStandard.jurisdiction_id, jurisdiction_id))))
    results = []
    for row in rows:
        searchable = " ".join(
            part
            for part in [row.standard_type, row.value_text, row.unit, row.condition_text, row.applies_to_land_use]
            if part
        )
        score = _score(searchable, terms) + _standard_bonus(row.standard_type, terms)
        if score <= 0:
            continue
        value = row.value_text or _numeric_value_text(row.value_numeric, row.unit)
        results.append(_evidence_from_fact(session, "development_standard", row.id, row.source_document_id, row.source_section_id, score, row.standard_type, value, row.confidence))
    return [item for item in results if item]


def _search_approval_paths(session, terms: List[str], jurisdiction_id: Optional[int]) -> List[EvidenceItem]:
    rows = list(session.scalars(select(ApprovalPath).where(*_jurisdiction_clause(ApprovalPath.jurisdiction_id, jurisdiction_id))))
    results = []
    for row in rows:
        searchable = " ".join(part for part in [row.approval_type, row.land_use_normalized, row.notes] if part)
        score = _score(searchable, terms) + _approval_bonus(row.approval_type, terms)
        if score <= 0:
            continue
        results.append(_evidence_from_fact(session, "approval_path", row.id, row.source_document_id, row.source_section_id, score, row.approval_type, row.notes or row.approval_type, row.confidence))
    return [item for item in results if item]


def _search_districts(session, terms: List[str], jurisdiction_id: Optional[int]) -> List[EvidenceItem]:
    rows = list(session.scalars(select(ZoningDistrict).where(*_jurisdiction_clause(ZoningDistrict.jurisdiction_id, jurisdiction_id))))
    results = []
    for row in rows:
        searchable = " ".join(part for part in [row.code, row.name, row.description] if part)
        score = _score(searchable, terms)
        if any(term in terms for term in ("district", "zone", "zoning")):
            score += 2.0
        if score <= 0:
            continue
        label = f"{row.code or ''} {row.name}".strip()
        results.append(_evidence_from_fact(session, "zoning_district", row.id, row.source_document_id, row.source_section_id, score, label, row.description or row.name, None))
    return [item for item in results if item]


def _search_sections(session, terms: List[str], jurisdiction_id: Optional[int]) -> List[EvidenceItem]:
    clauses = []
    for term in terms[:8]:
        like_term = f"%{term}%"
        clauses.append(func.lower(DocumentSection.body_text).like(like_term))
        clauses.append(func.lower(DocumentSection.heading).like(like_term))
    query = (
        select(DocumentSection, Document, Jurisdiction)
        .join(Document, Document.id == DocumentSection.document_id)
        .join(Jurisdiction, Jurisdiction.id == Document.jurisdiction_id)
    )
    if jurisdiction_id:
        query = query.where(Document.jurisdiction_id == jurisdiction_id)
    if clauses:
        query = query.where(or_(*clauses))
    rows = session.execute(query.limit(30)).all()
    results: List[EvidenceItem] = []
    for section, document, jurisdiction in rows:
        searchable = " ".join(part for part in [section.heading, section.body_text] if part)
        score = _score(searchable, terms)
        score += _document_bonus(document, section, terms)
        if score <= 1:
            continue
        source_url = session.scalar(
            select(Source.source_url)
            .join(Artifact, Artifact.source_id == Source.id)
            .join(Document, Document.artifact_id == Artifact.id)
            .where(Document.id == document.id)
        )
        results.append(
            EvidenceItem(
                evidence_id="",
                entity_type="section",
                score=score,
                jurisdiction=jurisdiction.name,
                document_title=document.title,
                section_heading=section.heading,
                citation_label=section.citation_label,
                quote_text=_clip(section.body_text, 420),
                source_url=source_url,
                page_number=section.page_start,
                fact_label=section.heading or section.citation_label or "Section",
                fact_value=None,
                fact_confidence=document.confidence_score,
            )
        )
    return results


def _evidence_from_fact(
    session,
    entity_type: str,
    entity_id: int,
    document_id: Optional[int],
    section_id: Optional[int],
    score: float,
    fact_label: str,
    fact_value: Optional[str],
    confidence: Optional[float],
) -> Optional[EvidenceItem]:
    citation = session.scalar(
        select(Citation).where(Citation.target_entity_type == entity_type, Citation.target_entity_id == entity_id).order_by(Citation.id.asc())
    )
    document = session.get(Document, document_id) if document_id else None
    section = session.get(DocumentSection, section_id) if section_id else None
    jurisdiction = session.get(Jurisdiction, document.jurisdiction_id) if document else None
    source_url = citation.url_at_extraction_time if citation and citation.url_at_extraction_time else None
    if document and not source_url:
        source_url = session.scalar(
            select(Source.source_url)
            .join(Artifact, Artifact.source_id == Source.id)
            .join(Document, Document.artifact_id == Artifact.id)
            .where(Document.id == document.id)
        )
    return EvidenceItem(
        evidence_id="",
        entity_type=entity_type,
        score=score,
        jurisdiction=jurisdiction.name if jurisdiction else "Unknown",
        document_title=document.title if document else "Unknown document",
        section_heading=section.heading if section else None,
        citation_label=(citation.citation_label if citation else None) or (section.citation_label if section else None),
        quote_text=(citation.quote_text if citation and citation.quote_text else None) or (section.body_text if section else "") or "",
        source_url=source_url,
        page_number=citation.page_number if citation else (section.page_start if section else None),
        fact_label=fact_label,
        fact_value=fact_value,
        fact_confidence=confidence,
    )


def _score(text: str, terms: List[str]) -> float:
    haystack = (text or "").lower()
    score = 0.0
    for term in terms:
        if term in haystack:
            score += 1.0
    return score


def _standard_bonus(standard_type: Optional[str], terms: List[str]) -> float:
    haystack = (standard_type or "").lower()
    bonuses = {
        "parking": ("parking",),
        "setback": ("setback", "front", "side", "rear"),
        "height": ("height",),
        "density": ("density",),
        "lot": ("lot", "area", "width"),
    }
    bonus = 0.0
    for needle, triggers in bonuses.items():
        if needle in haystack and any(trigger in terms for trigger in triggers):
            bonus += 2.0
    return bonus


def _approval_bonus(approval_type: Optional[str], terms: List[str]) -> float:
    haystack = (approval_type or "").lower()
    if "conditional" in haystack and any(term in terms for term in ("conditional", "approval", "permit")):
        return 2.0
    if any(token in haystack for token in ("planning_commission", "city_council", "public_hearing")) and any(
        term in terms for term in ("hearing", "commission", "council", "approval")
    ):
        return 2.0
    return 0.0


def _document_bonus(document: Document, section: DocumentSection, terms: List[str]) -> float:
    bonus = 0.0
    title = (document.title or "").lower()
    heading = (section.heading or "").lower()
    body = (section.body_text or "").lower()
    if document.document_type in {"municipal_code_html", "municipal_code_pdf"}:
        bonus += 2.0
    elif document.document_type == "planning_homepage":
        bonus += 1.0
    if any(token in f"{title} {heading}" for token in ("zoning", "land use", "planning", "conditional use", "district", "setback", "parking")):
        bonus += 1.5
    if "this website uses cookies" in body or "welcome to our new website" in body:
        bonus -= 3.0
    if title in {"home | centerville city", "eagle mountain city website"}:
        bonus -= 1.5
    if "townhome" in " ".join(terms) and "townhome" in body:
        bonus += 1.5
    return bonus


def _numeric_value_text(value_numeric: Optional[float], unit: Optional[str]) -> Optional[str]:
    if value_numeric is None:
        return None
    if unit:
        return f"{value_numeric:g} {unit}"
    return f"{value_numeric:g}"


def _jurisdiction_clause(column, jurisdiction_id: Optional[int]):
    if jurisdiction_id:
        return [column == jurisdiction_id]
    return []


def _clip(text: str, length: int) -> str:
    if not text:
        return ""
    compact = " ".join(text.split())
    if len(compact) <= length:
        return compact
    return compact[: length - 1].rstrip() + "…"
