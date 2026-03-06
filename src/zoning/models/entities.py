from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from zoning.db.base import Base


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Jurisdiction(TimestampMixin, Base):
    __tablename__ = "jurisdictions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    type: Mapped[str] = mapped_column(String(64))
    county_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    state_code: Mapped[str] = mapped_column(String(2), default="UT")
    official_website_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    planning_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    code_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    gis_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    zoning_map_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    future_land_use_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    sources: Mapped[list[Source]] = relationship(back_populates="jurisdiction", cascade="all, delete-orphan")
    documents: Mapped[list[Document]] = relationship(back_populates="jurisdiction")


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    jurisdiction_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jurisdictions.id"), nullable=True)
    source_type: Mapped[str] = mapped_column(String(64), index=True)
    source_url: Mapped[str] = mapped_column(Text)
    officiality_status: Mapped[str] = mapped_column(String(32), default="official")
    format_type: Mapped[str] = mapped_column(String(32), default="html")
    title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_confidence: Mapped[float] = mapped_column(Float, default=0.8)
    crawl_eligibility: Mapped[bool] = mapped_column(Boolean, default=True)
    last_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    discovered_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    jurisdiction: Mapped[Optional[Jurisdiction]] = relationship(back_populates="sources")
    artifacts: Mapped[list[Artifact]] = relationship(back_populates="source", cascade="all, delete-orphan")
    crawl_runs: Mapped[list[CrawlRun]] = relationship(back_populates="source", cascade="all, delete-orphan")


class CrawlRun(Base):
    __tablename__ = "crawl_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    status: Mapped[str] = mapped_column(String(32), default="pending")
    start_time: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    end_time: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    artifact_count: Mapped[int] = mapped_column(Integer, default=0)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    warning_count: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    source: Mapped[Source] = relationship(back_populates="crawl_runs")


class Artifact(Base):
    __tablename__ = "artifacts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    fetch_url: Mapped[str] = mapped_column(Text)
    blob_path_raw: Mapped[str] = mapped_column(Text)
    content_type: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    http_status: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    etag: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    last_modified_header: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    content_hash: Mapped[str] = mapped_column(String(128), index=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    fetch_success: Mapped[bool] = mapped_column(Boolean, default=True)
    parser_status: Mapped[str] = mapped_column(String(32), default="pending")
    parse_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    source: Mapped[Source] = relationship(back_populates="artifacts")
    document: Mapped[Optional[Document]] = relationship(back_populates="artifact", uselist=False)


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    artifact_id: Mapped[int] = mapped_column(ForeignKey("artifacts.id"))
    jurisdiction_id: Mapped[int] = mapped_column(ForeignKey("jurisdictions.id"))
    document_type: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(512))
    effective_date: Mapped[Optional[datetime]] = mapped_column(Date, nullable=True)
    publication_date: Mapped[Optional[datetime]] = mapped_column(Date, nullable=True)
    scrape_date: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    language: Mapped[str] = mapped_column(String(16), default="en")
    text_blob_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    normalized_blob_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    version_label: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    supersedes_document_id: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id"), nullable=True)
    confidence_score: Mapped[float] = mapped_column(Float, default=0.5)

    artifact: Mapped[Artifact] = relationship(back_populates="document")
    jurisdiction: Mapped[Jurisdiction] = relationship(back_populates="documents")
    sections: Mapped[list[DocumentSection]] = relationship(back_populates="document", cascade="all, delete-orphan")


class DocumentSection(Base):
    __tablename__ = "document_sections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"))
    parent_section_id: Mapped[Optional[int]] = mapped_column(ForeignKey("document_sections.id"), nullable=True)
    section_path: Mapped[str] = mapped_column(String(512))
    heading: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    heading_level: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    section_number: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    body_text: Mapped[str] = mapped_column(Text)
    chunk_index: Mapped[int] = mapped_column(Integer, default=0)
    page_start: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    page_end: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    citation_label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    document: Mapped[Document] = relationship(back_populates="sections")


class ZoningDistrict(Base):
    __tablename__ = "zoning_districts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    jurisdiction_id: Mapped[int] = mapped_column(ForeignKey("jurisdictions.id"))
    code: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_document_id: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id"), nullable=True)
    source_section_id: Mapped[Optional[int]] = mapped_column(ForeignKey("document_sections.id"), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class ZoningOverlay(Base):
    __tablename__ = "zoning_overlays"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    jurisdiction_id: Mapped[int] = mapped_column(ForeignKey("jurisdictions.id"))
    code: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_document_id: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id"), nullable=True)
    source_section_id: Mapped[Optional[int]] = mapped_column(ForeignKey("document_sections.id"), nullable=True)


class LandUsePermission(Base):
    __tablename__ = "land_use_permissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    jurisdiction_id: Mapped[int] = mapped_column(ForeignKey("jurisdictions.id"))
    zoning_district_id: Mapped[Optional[int]] = mapped_column(ForeignKey("zoning_districts.id"), nullable=True)
    land_use_normalized: Mapped[str] = mapped_column(String(255))
    local_land_use_label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    permission_type: Mapped[str] = mapped_column(String(32), default="unknown")
    conditions_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_document_id: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id"), nullable=True)
    source_section_id: Mapped[Optional[int]] = mapped_column(ForeignKey("document_sections.id"), nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)


class DevelopmentStandard(Base):
    __tablename__ = "development_standards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    jurisdiction_id: Mapped[int] = mapped_column(ForeignKey("jurisdictions.id"))
    zoning_district_id: Mapped[Optional[int]] = mapped_column(ForeignKey("zoning_districts.id"), nullable=True)
    standard_type: Mapped[str] = mapped_column(String(128))
    value_numeric: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    value_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    unit: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    condition_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    applies_to_land_use: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    source_document_id: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id"), nullable=True)
    source_section_id: Mapped[Optional[int]] = mapped_column(ForeignKey("document_sections.id"), nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)


class ApprovalPath(Base):
    __tablename__ = "approval_paths"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    jurisdiction_id: Mapped[int] = mapped_column(ForeignKey("jurisdictions.id"))
    land_use_normalized: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    zoning_district_id: Mapped[Optional[int]] = mapped_column(ForeignKey("zoning_districts.id"), nullable=True)
    approval_type: Mapped[str] = mapped_column(String(64))
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_document_id: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id"), nullable=True)
    source_section_id: Mapped[Optional[int]] = mapped_column(ForeignKey("document_sections.id"), nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)


class Citation(Base):
    __tablename__ = "citations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target_entity_type: Mapped[str] = mapped_column(String(64))
    target_entity_id: Mapped[int] = mapped_column(Integer)
    document_id: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id"), nullable=True)
    section_id: Mapped[Optional[int]] = mapped_column(ForeignKey("document_sections.id"), nullable=True)
    quote_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    citation_label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    page_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    url_at_extraction_time: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class MapLayer(Base):
    __tablename__ = "map_layers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    jurisdiction_id: Mapped[int] = mapped_column(ForeignKey("jurisdictions.id"))
    source_id: Mapped[Optional[int]] = mapped_column(ForeignKey("sources.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(255))
    layer_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    service_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    layer_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    geometry_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    fields_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ExtractionRun(Base):
    __tablename__ = "extraction_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    jurisdiction_id: Mapped[int] = mapped_column(ForeignKey("jurisdictions.id"))
    document_id: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id"), nullable=True)
    extractor_name: Mapped[str] = mapped_column(String(128))
    started_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="running")
    facts_created: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class ExtractedFact(Base):
    __tablename__ = "extracted_facts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    extraction_run_id: Mapped[Optional[int]] = mapped_column(ForeignKey("extraction_runs.id"), nullable=True)
    jurisdiction_id: Mapped[int] = mapped_column(ForeignKey("jurisdictions.id"))
    document_id: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id"), nullable=True)
    section_id: Mapped[Optional[int]] = mapped_column(ForeignKey("document_sections.id"), nullable=True)
    fact_type: Mapped[str] = mapped_column(String(128))
    normalized_field: Mapped[str] = mapped_column(String(255))
    value_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    value_numeric: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    unit: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    conditions_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    stale: Mapped[bool] = mapped_column(Boolean, default=False)
    conflict_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ChangeHistory(Base):
    __tablename__ = "change_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[Optional[int]] = mapped_column(ForeignKey("sources.id"), nullable=True)
    artifact_id_old: Mapped[Optional[int]] = mapped_column(ForeignKey("artifacts.id"), nullable=True)
    artifact_id_new: Mapped[Optional[int]] = mapped_column(ForeignKey("artifacts.id"), nullable=True)
    document_id_old: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id"), nullable=True)
    document_id_new: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id"), nullable=True)
    change_type: Mapped[str] = mapped_column(String(64))
    change_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    detected_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
