from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

from sqlalchemy import func, select

from zoning.models import (
    ApprovalPath,
    Artifact,
    DevelopmentStandard,
    Document,
    Jurisdiction,
    LandUsePermission,
    Source,
    ZoningDistrict,
)


def export_source_registry(session, output_dir: Path) -> Tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = [_jurisdiction_source_row(session, jurisdiction) for jurisdiction in session.scalars(select(Jurisdiction).order_by(Jurisdiction.name))]
    csv_path = output_dir / "statewide_source_registry.csv"
    json_path = output_dir / "statewide_source_registry.json"
    _write_csv(csv_path, rows)
    json_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return csv_path, json_path


def export_coverage_report(session, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = [compute_jurisdiction_coverage(session, jurisdiction) for jurisdiction in session.scalars(select(Jurisdiction).order_by(Jurisdiction.name))]
    path = output_dir / "statewide_coverage_report.csv"
    _write_csv(path, rows)
    return path


def export_statewide_extraction_summary(session, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    jurisdictions = list(session.scalars(select(Jurisdiction).order_by(Jurisdiction.name)))
    coverages = [compute_jurisdiction_coverage(session, jurisdiction) for jurisdiction in jurisdictions]
    summary = {
        "totals": {
            "jurisdictions": len(coverages),
            "sources": session.scalar(select(func.count(Source.id))) or 0,
            "artifacts": session.scalar(select(func.count(Artifact.id))) or 0,
            "documents": session.scalar(select(func.count(Document.id))) or 0,
            "districts": session.scalar(select(func.count(ZoningDistrict.id))) or 0,
            "standards": session.scalar(select(func.count(DevelopmentStandard.id))) or 0,
            "permissions": session.scalar(select(func.count(LandUsePermission.id))) or 0,
            "approval_paths": session.scalar(select(func.count(ApprovalPath.id))) or 0,
        },
        "coverage_counts": {
            "planning_page_found": sum(1 for row in coverages if row["planning_page_found"] == "yes"),
            "code_source_found": sum(1 for row in coverages if row["code_source_found"] == "yes"),
            "zoning_map_found": sum(1 for row in coverages if row["zoning_map_found"] == "yes"),
            "future_land_use_found": sum(1 for row in coverages if row["future_land_use_found"] == "yes"),
            "gis_found": sum(1 for row in coverages if row["gis_found"] == "yes"),
            "districts_extracted": sum(1 for row in coverages if row["districts_extracted"] == "yes"),
            "standards_extracted": sum(1 for row in coverages if row["standards_extracted"] == "yes"),
            "permissions_extracted": sum(1 for row in coverages if row["permissions_extracted"] == "yes"),
            "approval_paths_extracted": sum(1 for row in coverages if row["approval_paths_extracted"] == "yes"),
        },
        "platform_breakdown": platform_breakdown(session, jurisdictions, coverages),
        "biggest_remaining_gaps": biggest_gaps(coverages),
    }
    path = output_dir / "statewide_extraction_summary.json"
    path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return path


def compute_jurisdiction_coverage(session, jurisdiction: Jurisdiction) -> Dict[str, str]:
    planning_url = _best_source_url(session, jurisdiction.id, {"planning_homepage"}) or jurisdiction.planning_url
    code_url = _best_source_url(session, jurisdiction.id, {"municipal_code_html", "municipal_code_pdf"}) or jurisdiction.code_url
    gis_url = _best_source_url(session, jurisdiction.id, {"arcgis_hub", "arcgis_rest"}) or jurisdiction.gis_url
    zoning_map_url = _best_source_url(session, jurisdiction.id, {"zoning_map_pdf", "static_map_image"}) or jurisdiction.zoning_map_url
    future_land_use_url = _best_source_url(session, jurisdiction.id, {"future_land_use_pdf"}) or jurisdiction.future_land_use_url
    district_count = session.scalar(select(func.count(ZoningDistrict.id)).where(ZoningDistrict.jurisdiction_id == jurisdiction.id)) or 0
    standard_count = session.scalar(select(func.count(DevelopmentStandard.id)).where(DevelopmentStandard.jurisdiction_id == jurisdiction.id)) or 0
    permission_count = session.scalar(select(func.count(LandUsePermission.id)).where(LandUsePermission.jurisdiction_id == jurisdiction.id)) or 0
    approval_count = session.scalar(select(func.count(ApprovalPath.id)).where(ApprovalPath.jurisdiction_id == jurisdiction.id)) or 0
    document_count = session.scalar(select(func.count(Document.id)).where(Document.jurisdiction_id == jurisdiction.id)) or 0
    artifact_count = session.scalar(
        select(func.count(Artifact.id))
        .join(Source, Source.id == Artifact.source_id)
        .where(Source.jurisdiction_id == jurisdiction.id)
    ) or 0
    return {
        "jurisdiction": jurisdiction.name,
        "type": jurisdiction.type,
        "county_name": jurisdiction.county_name or "",
        "official_website_url": jurisdiction.official_website_url or "",
        "code_platform_family": classify_platform(code_url),
        "planning_page_found": yesno(bool(planning_url)),
        "code_source_found": yesno(bool(code_url)),
        "zoning_map_found": yesno(bool(zoning_map_url)),
        "future_land_use_found": yesno(bool(future_land_use_url)),
        "gis_found": yesno(bool(gis_url)),
        "districts_extracted": yesno(district_count > 0),
        "standards_extracted": yesno(standard_count > 0),
        "permissions_extracted": yesno(permission_count > 0),
        "approval_paths_extracted": yesno(approval_count > 0),
        "district_count": str(district_count),
        "standard_count": str(standard_count),
        "permission_count": str(permission_count),
        "approval_path_count": str(approval_count),
        "document_count": str(document_count),
        "artifact_count": str(artifact_count),
    }


def biggest_gaps(coverages: List[Dict[str, str]]) -> Dict[str, List[str]]:
    gap_fields = [
        "planning_page_found",
        "code_source_found",
        "zoning_map_found",
        "future_land_use_found",
        "gis_found",
        "districts_extracted",
        "standards_extracted",
        "permissions_extracted",
        "approval_paths_extracted",
    ]
    gaps: Dict[str, List[str]] = {}
    for field in gap_fields:
        missing = [row["jurisdiction"] for row in coverages if row[field] == "no"]
        gaps[field] = missing[:25]
    return gaps


def platform_breakdown(session, jurisdictions: List[Jurisdiction], coverages: List[Dict[str, str]]) -> Dict[str, object]:
    coverage_by_name = {row["jurisdiction"]: row for row in coverages}
    platform_rows: Dict[str, Dict[str, int]] = {}
    no_code_source: List[str] = []
    code_no_docs: List[str] = []
    docs_no_districts: List[str] = []
    districts_no_standards: List[str] = []
    blocked_by_platform: Dict[str, List[str]] = {}
    for jurisdiction in jurisdictions:
        coverage = coverage_by_name[jurisdiction.name]
        platform = classify_platform(jurisdiction.code_url)
        bucket = platform_rows.setdefault(platform, {"jurisdictions": 0, "with_code_source": 0, "with_districts": 0, "with_standards": 0})
        bucket["jurisdictions"] += 1
        if coverage["code_source_found"] == "yes":
            bucket["with_code_source"] += 1
        if coverage["districts_extracted"] == "yes":
            bucket["with_districts"] += 1
        if coverage["standards_extracted"] == "yes":
            bucket["with_standards"] += 1
        if coverage["code_source_found"] == "no":
            no_code_source.append(jurisdiction.name)
        elif coverage["document_count"] == "0":
            code_no_docs.append(jurisdiction.name)
        elif coverage["districts_extracted"] == "no":
            docs_no_districts.append(jurisdiction.name)
        elif coverage["standards_extracted"] == "no":
            districts_no_standards.append(jurisdiction.name)
        if jurisdiction.code_url and _is_blocked_jurisdiction(session, jurisdiction):
            blocked_by_platform.setdefault(platform, []).append(jurisdiction.name)
    return {
        "by_platform_family": platform_rows,
        "jurisdictions_with_no_code_source": no_code_source[:100],
        "jurisdictions_with_code_source_but_no_documents": code_no_docs[:100],
        "jurisdictions_with_documents_but_no_districts": docs_no_districts[:100],
        "jurisdictions_with_districts_but_no_standards": districts_no_standards[:100],
        "blocked_jurisdictions_by_platform_family": {key: value[:100] for key, value in blocked_by_platform.items()},
    }


def _jurisdiction_source_row(session, jurisdiction: Jurisdiction) -> Dict[str, str]:
    planning_url = _best_source_url(session, jurisdiction.id, {"planning_homepage"}) or jurisdiction.planning_url
    code_url = _best_source_url(session, jurisdiction.id, {"municipal_code_html", "municipal_code_pdf"}) or jurisdiction.code_url
    gis_url = _best_source_url(session, jurisdiction.id, {"arcgis_hub", "arcgis_rest"}) or jurisdiction.gis_url
    zoning_map_url = _best_source_url(session, jurisdiction.id, {"zoning_map_pdf", "static_map_image"}) or jurisdiction.zoning_map_url
    future_land_use_url = _best_source_url(session, jurisdiction.id, {"future_land_use_pdf"}) or jurisdiction.future_land_use_url
    source_count = session.scalar(select(func.count(Source.id)).where(Source.jurisdiction_id == jurisdiction.id)) or 0
    last_crawled_at = session.scalar(
        select(func.max(Artifact.fetched_at))
        .join(Source, Source.id == Artifact.source_id)
        .where(Source.jurisdiction_id == jurisdiction.id)
    )
    return {
        "jurisdiction": jurisdiction.name,
        "type": jurisdiction.type,
        "county_name": jurisdiction.county_name or "",
        "official_website_url": jurisdiction.official_website_url or "",
        "planning_url": planning_url or "",
        "code_url": code_url or "",
        "code_platform_family": classify_platform(code_url),
        "gis_url": gis_url or "",
        "zoning_map_url": zoning_map_url or "",
        "future_land_use_url": future_land_use_url or "",
        "source_count": str(source_count),
        "last_crawled_at": last_crawled_at.isoformat() if last_crawled_at else "",
    }


def _write_csv(path: Path, rows: List[Dict[str, str]]) -> None:
    fieldnames = list(rows[0].keys()) if rows else ["jurisdiction"]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def yesno(value: bool) -> str:
    return "yes" if value else "no"


def classify_platform(url: Optional[str]) -> str:
    if not url:
        return "none"
    host = urlparse(url).netloc.lower()
    path = urlparse(url).path.lower()
    if "municode" in host:
        return "municode"
    if "amlegal" in host:
        return "amlegal"
    if "codepublishing" in host:
        return "codepublishing"
    if "municipalcodeonline" in host or "civicplus" in host or "county-code" in path:
        return "civicplus_codification"
    if url.lower().endswith(".pdf") or "/file/" in path:
        return "pdf"
    return "custom_html"


def _is_blocked_jurisdiction(session, jurisdiction: Jurisdiction) -> bool:
    rows = session.execute(
        select(Artifact.content_type, Document.title)
        .join(Source, Source.id == Artifact.source_id)
        .outerjoin(Document, Document.artifact_id == Artifact.id)
        .where(Source.jurisdiction_id == jurisdiction.id, Artifact.fetch_success.is_(True))
    ).all()
    for content_type, title in rows:
        title_text = (title or "").lower()
        if "just a moment" in title_text or "attention required" in title_text:
            return True
        content_text = (content_type or "").lower()
        if "cloudflare" in content_text:
            return True
    return False


def _best_source_url(session, jurisdiction_id: int, source_types: Set[str]) -> Optional[str]:
    rows = list(
        session.scalars(
            select(Source).where(Source.jurisdiction_id == jurisdiction_id, Source.source_type.in_(source_types), Source.active.is_(True))
        )
    )
    if not rows:
        return None
    rows.sort(key=lambda row: (row.source_confidence or 0.0, len(row.source_url or "")), reverse=True)
    return rows[0].source_url
