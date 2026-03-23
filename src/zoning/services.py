from __future__ import annotations

import json
from difflib import unified_diff
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Optional

from sqlalchemy import select

from zoning.models import (
    ApprovalPath,
    Artifact,
    Citation,
    ChangeHistory,
    DevelopmentStandard,
    Document,
    DocumentSection,
    ExtractedFact,
    ExtractionRun,
    Jurisdiction,
    LandUsePermission,
    MapLayer,
    Source,
    ZoningDistrict,
    ZoningOverlay,
)
from zoning.sources.crawlers.factory import get_crawler_for
from zoning.sources.discover.registry import seed_jurisdictions, seed_sources_for_jurisdiction, seed_statewide_jurisdictions
from zoning.sources.extractors.rules import extract_facts
from zoning.sources.parsers.factory import get_parser_for
from zoning.exports.reports import export_coverage_report, export_source_registry, export_statewide_extraction_summary
from zoning.storage.factory import get_storage


def discover_jurisdictions(session, statewide: bool = False, http_client=None) -> dict[str, int]:
    created_jurisdictions = seed_statewide_jurisdictions(session, http_client=http_client) if statewide else seed_jurisdictions(session)
    created_sources = 0
    for jurisdiction in session.scalars(select(Jurisdiction)):
        created_sources += seed_sources_for_jurisdiction(session, jurisdiction)
    return {"jurisdictions_created": created_jurisdictions, "sources_created": created_sources}


def crawl_source(session, source: Source, http_client=None) -> Artifact:
    storage = get_storage()
    latest_artifact = session.scalar(
        select(Artifact).where(Artifact.source_id == source.id, Artifact.fetch_success.is_(True)).order_by(Artifact.fetched_at.desc())
    )
    crawler = get_crawler_for(source.source_type, storage=storage, http_client=http_client)
    result = crawler.crawl(session, source)
    source.last_verified_at = datetime.utcnow()
    source.last_seen_at = datetime.utcnow()
    if latest_artifact and latest_artifact.content_hash != result.artifact.content_hash:
        session.add(
            ChangeHistory(
                source_id=source.id,
                artifact_id_old=latest_artifact.id,
                artifact_id_new=result.artifact.id,
                change_type="content_hash_changed",
                change_summary="Artifact content hash changed between crawl runs.",
            )
        )
    _sync_jurisdiction_source_fields(session, source.jurisdiction_id)
    session.commit()
    return result.artifact


def crawl_jurisdiction(session, slug: str, http_client=None, max_depth: int = 1) -> list[Artifact]:
    jurisdiction = session.scalar(select(Jurisdiction).where(Jurisdiction.slug == slug))
    if not jurisdiction:
        raise ValueError(f"unknown jurisdiction slug: {slug}")
    artifacts = []
    seen_source_ids = set()
    initial_sources = list(
        session.scalars(
            select(Source).where(
                Source.jurisdiction_id == jurisdiction.id,
                Source.crawl_eligibility.is_(True),
                Source.active.is_(True),
            )
        )
    )
    frontier = [(source.id, 0) for source in initial_sources]
    while frontier:
        source_id, depth = frontier.pop(0)
        if source_id in seen_source_ids or depth > max_depth:
            continue
        seen_source_ids.add(source_id)
        source = session.get(Source, source_id)
        if not source or not source.active or not source.crawl_eligibility:
            continue
        artifacts.append(crawl_source(session, source, http_client=http_client))
        if depth < max_depth:
            children = list(
                session.scalars(
                    select(Source).where(
                        Source.jurisdiction_id == jurisdiction.id,
                        Source.crawl_eligibility.is_(True),
                        Source.active.is_(True),
                    )
                )
            )
            frontier.extend((child.id, depth + 1) for child in children if child.id not in seen_source_ids)
    return artifacts


def parse_artifact(session, artifact_id: int) -> Document:
    artifact = session.get(Artifact, artifact_id)
    if not artifact:
        raise ValueError(f"unknown artifact id: {artifact_id}")
    storage = get_storage()
    content = storage.read_bytes(artifact.blob_path_raw)
    parser = get_parser_for(artifact)
    parsed = parser.parse(content, artifact.source.source_type)
    artifact.parser_status = "parsed"
    jurisdiction_id = artifact.source.jurisdiction_id
    normalized_base = PurePosixPath(
        "normalized-documents",
        "normalized",
        "utah",
        artifact.source.jurisdiction.slug if artifact.source.jurisdiction else "unknown",
        artifact.source.source_type,
        str(artifact.id),
    )
    text_blob_path = str(normalized_base / "document.txt")
    normalized_blob_path = str(normalized_base / "document.json")
    storage.write_bytes(text_blob_path, parsed.text.encode("utf-8"))
    storage.write_json(
        normalized_blob_path,
        {
            "title": parsed.title,
            "document_type": parsed.document_type,
            "metadata": parsed.metadata,
            "sections": [section.__dict__ for section in parsed.sections],
        },
    )
    prior_document = session.scalar(select(Document).where(Document.artifact_id == artifact.id))
    if prior_document:
        return prior_document
    superseded_document = session.scalar(
        select(Document)
        .join(Artifact, Artifact.id == Document.artifact_id)
        .where(Artifact.source_id == artifact.source_id)
        .order_by(Document.scrape_date.desc())
    )
    document = Document(
        artifact_id=artifact.id,
        jurisdiction_id=jurisdiction_id,
        document_type=parsed.document_type,
        title=parsed.title,
        scrape_date=datetime.utcnow(),
        text_blob_path=text_blob_path,
        normalized_blob_path=normalized_blob_path,
        supersedes_document_id=superseded_document.id if superseded_document else None,
        confidence_score=0.7,
    )
    session.add(document)
    session.commit()
    for index, section in enumerate(parsed.sections):
        session.add(
            DocumentSection(
                document_id=document.id,
                section_path=section.section_path,
                heading=section.heading,
                heading_level=section.heading_level,
                section_number=section.section_number,
                body_text=section.body_text,
                chunk_index=index,
                page_start=section.page_start,
                page_end=section.page_end,
                citation_label=section.heading or section.section_path,
            )
        )
    session.commit()
    if superseded_document:
        _record_document_changes(session, superseded_document, document, parsed.text)
    return document


def parse_jurisdiction(session, slug: str) -> list[Document]:
    jurisdiction = session.scalar(select(Jurisdiction).where(Jurisdiction.slug == slug))
    if not jurisdiction:
        raise ValueError(f"unknown jurisdiction slug: {slug}")
    documents = []
    sources = list(session.scalars(select(Source).where(Source.jurisdiction_id == jurisdiction.id, Source.active.is_(True))))
    for source in sources:
        latest = session.scalar(
            select(Artifact).where(Artifact.source_id == source.id, Artifact.fetch_success.is_(True)).order_by(Artifact.fetched_at.desc())
        )
        if latest:
            document = parse_artifact(session, latest.id)
            documents.append(document)
            if document.document_type in {"arcgis_rest", "arcgis_hub"}:
                ingest_map_layers_from_document(session, document.id)
    return documents


def extract_jurisdiction(session, slug: str) -> dict[str, int]:
    jurisdiction = session.scalar(select(Jurisdiction).where(Jurisdiction.slug == slug))
    if not jurisdiction:
        raise ValueError(f"unknown jurisdiction slug: {slug}")
    counts = {"districts": 0, "overlays": 0, "permissions": 0, "standards": 0, "approval_paths": 0, "citations": 0, "fact_rows": 0}
    _mark_existing_facts_stale(session, jurisdiction.id)
    _delete_existing_structured_outputs(session, jurisdiction.id)
    extraction_run = ExtractionRun(jurisdiction_id=jurisdiction.id, extractor_name="rules_v1", status="running")
    session.add(extraction_run)
    session.commit()
    for document in _latest_documents_for_jurisdiction(session, jurisdiction.id):
        for section in document.sections:
            section_text = "\n".join(part for part in [section.heading, section.body_text] if part)
            for fact in extract_facts(section_text, citation_label=section.citation_label):
                target_id = None
                extracted_fact = ExtractedFact(
                    extraction_run_id=extraction_run.id,
                    jurisdiction_id=jurisdiction.id,
                    document_id=document.id,
                    section_id=section.id,
                    fact_type=fact.entity_type,
                    normalized_field=_normalized_field_for_fact(fact.entity_type, fact.payload),
                    value_text=_value_text_for_fact(fact.entity_type, fact.payload),
                    value_numeric=fact.payload.get("value_numeric"),
                    unit=fact.payload.get("unit"),
                    conditions_text=fact.payload.get("conditions_text"),
                    confidence=fact.confidence,
                )
                _flag_conflicts(session, jurisdiction.id, extracted_fact)
                session.add(extracted_fact)
                counts["fact_rows"] += 1
                if fact.entity_type == "zoning_district":
                    row = ZoningDistrict(
                        jurisdiction_id=jurisdiction.id,
                        code=fact.payload.get("code"),
                        name=fact.payload["name"],
                        description=None,
                        source_document_id=document.id,
                        source_section_id=section.id,
                    )
                    session.add(row)
                    session.flush()
                    counts["districts"] += 1
                    target_id = row.id
                elif fact.entity_type == "land_use_permission":
                    row = LandUsePermission(
                        jurisdiction_id=jurisdiction.id,
                        zoning_district_id=None,
                        land_use_normalized=fact.payload["land_use_normalized"],
                        permission_type=fact.payload["permission_type"],
                        source_document_id=document.id,
                        source_section_id=section.id,
                        confidence=fact.confidence,
                    )
                    session.add(row)
                    session.flush()
                    counts["permissions"] += 1
                    target_id = row.id
                elif fact.entity_type == "zoning_overlay":
                    row = ZoningOverlay(
                        jurisdiction_id=jurisdiction.id,
                        code=fact.payload.get("code"),
                        name=fact.payload["name"],
                        description=None,
                        source_document_id=document.id,
                        source_section_id=section.id,
                    )
                    session.add(row)
                    session.flush()
                    counts["overlays"] += 1
                    target_id = row.id
                elif fact.entity_type == "development_standard":
                    row = DevelopmentStandard(
                        jurisdiction_id=jurisdiction.id,
                        zoning_district_id=None,
                        standard_type=fact.payload["standard_type"],
                        value_numeric=fact.payload.get("value_numeric"),
                        unit=fact.payload.get("unit"),
                        source_document_id=document.id,
                        source_section_id=section.id,
                        confidence=fact.confidence,
                    )
                    session.add(row)
                    session.flush()
                    counts["standards"] += 1
                    target_id = row.id
                elif fact.entity_type == "approval_path":
                    row = ApprovalPath(
                        jurisdiction_id=jurisdiction.id,
                        land_use_normalized=fact.payload.get("land_use_normalized"),
                        zoning_district_id=None,
                        approval_type=fact.payload["approval_type"],
                        notes=fact.payload.get("notes"),
                        source_document_id=document.id,
                        source_section_id=section.id,
                        confidence=fact.confidence,
                    )
                    session.add(row)
                    session.flush()
                    counts["approval_paths"] += 1
                    target_id = row.id
                if target_id:
                    session.add(
                        Citation(
                            target_entity_type=fact.entity_type,
                            target_entity_id=target_id,
                            document_id=document.id,
                            section_id=section.id,
                            quote_text=fact.quote_text,
                            citation_label=fact.citation_label,
                            page_number=section.page_start,
                            url_at_extraction_time=artifact_url_for_document(session, document.id),
                        )
                    )
                    counts["citations"] += 1
    extraction_run.status = "success"
    extraction_run.facts_created = counts["fact_rows"]
    extraction_run.completed_at = datetime.utcnow()
    session.commit()
    return counts


def artifact_url_for_document(session, document_id: int) -> Optional[str]:
    document = session.get(Document, document_id)
    return document.artifact.fetch_url if document else None


def export_jurisdiction_summary(session, slug: str, output_dir: Path) -> Path:
    jurisdiction = session.scalar(select(Jurisdiction).where(Jurisdiction.slug == slug))
    if not jurisdiction:
        raise ValueError(f"unknown jurisdiction slug: {slug}")
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"{slug}_zoning_summary.json"
    payload = {
        "jurisdiction": jurisdiction.name,
        "districts": [
            {"code": district.code, "name": district.name}
            for district in session.scalars(select(ZoningDistrict).where(ZoningDistrict.jurisdiction_id == jurisdiction.id))
        ],
        "generated_at": datetime.utcnow().isoformat(),
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def ingest_map_layers_from_document(session, document_id: int) -> int:
    document = session.get(Document, document_id)
    if not document or document.document_type not in {"arcgis_rest", "arcgis_hub"}:
        return 0
    storage = get_storage()
    content = storage.read_bytes(document.normalized_blob_path)
    payload = json.loads(content.decode("utf-8"))
    layers = payload.get("metadata", {}).get("layers", []) or payload.get("raw_layers", [])
    fields = payload.get("metadata", {}).get("fields", [])
    session.query(MapLayer).filter(MapLayer.source_id == document.artifact.source_id).delete()
    created = 0
    for layer in layers:
        session.add(
            MapLayer(
                jurisdiction_id=document.jurisdiction_id,
                source_id=document.artifact.source_id,
                name=layer.get("name", f"layer-{layer.get('id', created)}"),
                layer_type=document.document_type,
                service_url=document.artifact.fetch_url,
                layer_id=str(layer.get("id")) if layer.get("id") is not None else None,
                geometry_type=layer.get("geometryType"),
                fields_json=json.dumps(fields) if fields else None,
                metadata_json=json.dumps(layer),
            )
        )
        created += 1
    session.commit()
    return created


def _normalized_field_for_fact(entity_type: str, payload: dict) -> str:
    if entity_type == "zoning_district":
        return "district_name"
    if entity_type == "zoning_overlay":
        return "overlay_name"
    if entity_type == "land_use_permission":
        return payload.get("land_use_normalized", "land_use")
    if entity_type == "development_standard":
        return payload.get("standard_type", "standard")
    if entity_type == "approval_path":
        return payload.get("approval_type", "approval_path")
    return entity_type


def _value_text_for_fact(entity_type: str, payload: dict) -> Optional[str]:
    if entity_type == "zoning_district":
        return payload.get("name")
    if entity_type == "zoning_overlay":
        return payload.get("name")
    if entity_type == "land_use_permission":
        return payload.get("permission_type")
    if entity_type == "development_standard":
        if payload.get("value_numeric") is not None:
            return str(payload.get("value_numeric"))
        return payload.get("value_text")
    if entity_type == "approval_path":
        return payload.get("approval_type")
    return None


def _latest_documents_for_jurisdiction(session, jurisdiction_id: int) -> list[Document]:
    sources = list(session.scalars(select(Source).where(Source.jurisdiction_id == jurisdiction_id)))
    documents = []
    for source in sources:
        latest_artifact = session.scalar(
            select(Artifact).where(Artifact.source_id == source.id, Artifact.fetch_success.is_(True)).order_by(Artifact.fetched_at.desc())
        )
        if not latest_artifact:
            continue
        document = session.scalar(select(Document).where(Document.artifact_id == latest_artifact.id))
        if document:
            documents.append(document)
    return documents


def _mark_existing_facts_stale(session, jurisdiction_id: int) -> None:
    for row in session.scalars(select(ExtractedFact).where(ExtractedFact.jurisdiction_id == jurisdiction_id, ExtractedFact.stale.is_(False))):
        row.stale = True
    session.commit()


def _delete_existing_structured_outputs(session, jurisdiction_id: int) -> None:
    session.query(Citation).filter(
        Citation.document_id.in_(select(Document.id).where(Document.jurisdiction_id == jurisdiction_id))
    ).delete(synchronize_session=False)
    session.query(DevelopmentStandard).filter(DevelopmentStandard.jurisdiction_id == jurisdiction_id).delete(synchronize_session=False)
    session.query(LandUsePermission).filter(LandUsePermission.jurisdiction_id == jurisdiction_id).delete(synchronize_session=False)
    session.query(ApprovalPath).filter(ApprovalPath.jurisdiction_id == jurisdiction_id).delete(synchronize_session=False)
    session.query(ZoningDistrict).filter(ZoningDistrict.jurisdiction_id == jurisdiction_id).delete(synchronize_session=False)
    session.query(ZoningOverlay).filter(ZoningOverlay.jurisdiction_id == jurisdiction_id).delete(synchronize_session=False)
    session.commit()


def _flag_conflicts(session, jurisdiction_id: int, extracted_fact: ExtractedFact) -> None:
    prior_facts = list(
        session.scalars(
            select(ExtractedFact).where(
                ExtractedFact.jurisdiction_id == jurisdiction_id,
                ExtractedFact.normalized_field == extracted_fact.normalized_field,
            )
        )
    )
    for prior in prior_facts:
        if prior.value_text != extracted_fact.value_text or prior.value_numeric != extracted_fact.value_numeric:
            prior.conflict_flag = True
            extracted_fact.conflict_flag = True
            session.add(
                ChangeHistory(
                    source_id=None,
                    document_id_old=prior.document_id,
                    document_id_new=extracted_fact.document_id,
                    change_type="conflicting_fact",
                    change_summary=(
                        f"Conflict on {extracted_fact.normalized_field}: "
                        f"prior value={prior.value_text or prior.value_numeric}, "
                        f"new value={extracted_fact.value_text or extracted_fact.value_numeric}"
                    ),
                )
            )


def _sync_jurisdiction_source_fields(session, jurisdiction_id: int) -> None:
    if not jurisdiction_id:
        return
    jurisdiction = session.get(Jurisdiction, jurisdiction_id)
    if not jurisdiction:
        return
    source_rows = list(session.scalars(select(Source).where(Source.jurisdiction_id == jurisdiction_id, Source.active.is_(True))))
    for row in source_rows:
        if row.source_type == "planning_homepage" and not jurisdiction.planning_url:
            jurisdiction.planning_url = row.source_url
        elif row.source_type in {"municipal_code_html", "municipal_code_pdf"} and not jurisdiction.code_url:
            jurisdiction.code_url = row.source_url
        elif row.source_type in {"arcgis_hub", "arcgis_rest"} and not jurisdiction.gis_url:
            jurisdiction.gis_url = row.source_url
        elif row.source_type == "zoning_map_pdf" and not jurisdiction.zoning_map_url:
            jurisdiction.zoning_map_url = row.source_url
        elif row.source_type == "future_land_use_pdf" and not jurisdiction.future_land_use_url:
            jurisdiction.future_land_use_url = row.source_url
    session.flush()


def _record_document_changes(session, prior_document: Document, new_document: Document, new_text: str) -> None:
    storage = get_storage()
    old_text = ""
    if prior_document.text_blob_path:
        old_text = storage.read_bytes(prior_document.text_blob_path).decode("utf-8", errors="ignore")
    if prior_document.title != new_document.title:
        session.add(
            ChangeHistory(
                source_id=new_document.artifact.source_id,
                document_id_old=prior_document.id,
                document_id_new=new_document.id,
                change_type="title_changed",
                change_summary=f"title changed from '{prior_document.title}' to '{new_document.title}'",
            )
        )
    if old_text != new_text:
        diff_lines = list(unified_diff(old_text.splitlines(), new_text.splitlines(), lineterm=""))
        session.add(
            ChangeHistory(
                source_id=new_document.artifact.source_id,
                document_id_old=prior_document.id,
                document_id_new=new_document.id,
                change_type="section_text_changed",
                change_summary="\n".join(diff_lines[:40]) if diff_lines else "text changed",
            )
        )
    session.commit()


def run_jurisdiction_pipeline(session, slug: str, max_depth: int = 1, output_dir: Optional[Path] = None, http_client=None) -> dict:
    artifacts = crawl_jurisdiction(session, slug, http_client=http_client, max_depth=max_depth)
    documents = parse_jurisdiction(session, slug)
    extraction = extract_jurisdiction(session, slug)
    summary_path = export_jurisdiction_summary(session, slug, output_dir or Path("./exports"))
    return {
        "artifacts_crawled": len(artifacts),
        "documents_parsed": len(documents),
        "extraction": extraction,
        "summary_path": str(summary_path),
    }


def crawl_statewide(session, max_depth: int = 1, http_client=None) -> dict:
    jurisdictions = list(session.scalars(select(Jurisdiction).where(Jurisdiction.active.is_(True)).order_by(Jurisdiction.name)))
    artifact_total = 0
    for jurisdiction in jurisdictions:
        if not jurisdiction.official_website_url and not jurisdiction.sources:
            continue
        artifact_total += len(crawl_jurisdiction(session, jurisdiction.slug, http_client=http_client, max_depth=max_depth))
    return {"jurisdictions": len(jurisdictions), "artifacts_crawled": artifact_total}


def parse_statewide(session) -> dict:
    jurisdictions = list(session.scalars(select(Jurisdiction).where(Jurisdiction.active.is_(True)).order_by(Jurisdiction.name)))
    document_total = 0
    for jurisdiction in jurisdictions:
        document_total += len(parse_jurisdiction(session, jurisdiction.slug))
    return {"jurisdictions": len(jurisdictions), "documents_parsed": document_total}


def extract_statewide(session) -> dict:
    jurisdictions = list(session.scalars(select(Jurisdiction).where(Jurisdiction.active.is_(True)).order_by(Jurisdiction.name)))
    totals = {"jurisdictions": len(jurisdictions), "districts": 0, "overlays": 0, "permissions": 0, "standards": 0, "approval_paths": 0, "citations": 0, "fact_rows": 0}
    for jurisdiction in jurisdictions:
        if not _latest_documents_for_jurisdiction(session, jurisdiction.id):
            continue
        result = extract_jurisdiction(session, jurisdiction.slug)
        for key in ("districts", "overlays", "permissions", "standards", "approval_paths", "citations", "fact_rows"):
            totals[key] += result.get(key, 0)
    return totals


def run_statewide_pipeline(session, max_depth: int = 1, output_dir: Optional[Path] = None, http_client=None) -> dict:
    crawl_result = crawl_statewide(session, max_depth=max_depth, http_client=http_client)
    parse_result = parse_statewide(session)
    extract_result = extract_statewide(session)
    export_dir = output_dir or Path("./exports")
    source_csv, source_json = export_source_registry(session, export_dir)
    coverage_csv = export_coverage_report(session, export_dir)
    extraction_summary = export_statewide_extraction_summary(session, export_dir)
    return {
        "crawl": crawl_result,
        "parse": parse_result,
        "extract": extract_result,
        "output_dir": str(export_dir),
        "exports": {
            "source_registry_csv": str(source_csv),
            "source_registry_json": str(source_json),
            "coverage_csv": str(coverage_csv),
            "extraction_summary_json": str(extraction_summary),
        },
    }
