"""initial schema"""

from alembic import op
import sqlalchemy as sa


revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "jurisdictions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("slug", sa.String(length=255), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("county_name", sa.String(length=255), nullable=True),
        sa.Column("state_code", sa.String(length=2), nullable=False),
        sa.Column("official_website_url", sa.Text(), nullable=True),
        sa.Column("planning_url", sa.Text(), nullable=True),
        sa.Column("code_url", sa.Text(), nullable=True),
        sa.Column("gis_url", sa.Text(), nullable=True),
        sa.Column("zoning_map_url", sa.Text(), nullable=True),
        sa.Column("future_land_use_url", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("slug"),
    )
    op.create_index("ix_jurisdictions_slug", "jurisdictions", ["slug"])
    op.create_table(
        "sources",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("jurisdiction_id", sa.Integer(), sa.ForeignKey("jurisdictions.id"), nullable=True),
        sa.Column("source_type", sa.String(length=64), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("officiality_status", sa.String(length=32), nullable=False),
        sa.Column("format_type", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("source_confidence", sa.Float(), nullable=False),
        sa.Column("crawl_eligibility", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_verified_at", sa.DateTime(), nullable=True),
        sa.Column("discovered_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_index("ix_sources_source_type", "sources", ["source_type"])
    op.create_table(
        "crawl_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("sources.id"), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("start_time", sa.DateTime(), nullable=False),
        sa.Column("end_time", sa.DateTime(), nullable=True),
        sa.Column("artifact_count", sa.Integer(), nullable=False),
        sa.Column("error_count", sa.Integer(), nullable=False),
        sa.Column("warning_count", sa.Integer(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
    )
    op.create_table(
        "artifacts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("sources.id"), nullable=False),
        sa.Column("fetch_url", sa.Text(), nullable=False),
        sa.Column("blob_path_raw", sa.Text(), nullable=False),
        sa.Column("content_type", sa.String(length=255), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("etag", sa.String(length=255), nullable=True),
        sa.Column("last_modified_header", sa.String(length=255), nullable=True),
        sa.Column("content_hash", sa.String(length=128), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.Column("fetch_success", sa.Boolean(), nullable=False),
        sa.Column("parser_status", sa.String(length=32), nullable=False),
        sa.Column("parse_error", sa.Text(), nullable=True),
    )
    op.create_index("ix_artifacts_content_hash", "artifacts", ["content_hash"])
    op.create_table(
        "documents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("artifact_id", sa.Integer(), sa.ForeignKey("artifacts.id"), nullable=False),
        sa.Column("jurisdiction_id", sa.Integer(), sa.ForeignKey("jurisdictions.id"), nullable=False),
        sa.Column("document_type", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=True),
        sa.Column("publication_date", sa.Date(), nullable=True),
        sa.Column("scrape_date", sa.DateTime(), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=False),
        sa.Column("text_blob_path", sa.Text(), nullable=True),
        sa.Column("normalized_blob_path", sa.Text(), nullable=True),
        sa.Column("version_label", sa.String(length=128), nullable=True),
        sa.Column("supersedes_document_id", sa.Integer(), sa.ForeignKey("documents.id"), nullable=True),
        sa.Column("confidence_score", sa.Float(), nullable=False),
    )
    op.create_table(
        "document_sections",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("document_id", sa.Integer(), sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("parent_section_id", sa.Integer(), sa.ForeignKey("document_sections.id"), nullable=True),
        sa.Column("section_path", sa.String(length=512), nullable=False),
        sa.Column("heading", sa.String(length=512), nullable=True),
        sa.Column("heading_level", sa.Integer(), nullable=True),
        sa.Column("section_number", sa.String(length=128), nullable=True),
        sa.Column("body_text", sa.Text(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("citation_label", sa.String(length=255), nullable=True),
    )
    op.create_table(
        "zoning_districts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("jurisdiction_id", sa.Integer(), sa.ForeignKey("jurisdictions.id"), nullable=False),
        sa.Column("code", sa.String(length=128), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("source_document_id", sa.Integer(), sa.ForeignKey("documents.id"), nullable=True),
        sa.Column("source_section_id", sa.Integer(), sa.ForeignKey("document_sections.id"), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_table(
        "land_use_permissions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("jurisdiction_id", sa.Integer(), sa.ForeignKey("jurisdictions.id"), nullable=False),
        sa.Column("zoning_district_id", sa.Integer(), sa.ForeignKey("zoning_districts.id"), nullable=True),
        sa.Column("land_use_normalized", sa.String(length=255), nullable=False),
        sa.Column("local_land_use_label", sa.String(length=255), nullable=True),
        sa.Column("permission_type", sa.String(length=32), nullable=False),
        sa.Column("conditions_text", sa.Text(), nullable=True),
        sa.Column("source_document_id", sa.Integer(), sa.ForeignKey("documents.id"), nullable=True),
        sa.Column("source_section_id", sa.Integer(), sa.ForeignKey("document_sections.id"), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False),
    )
    op.create_table(
        "zoning_overlays",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("jurisdiction_id", sa.Integer(), sa.ForeignKey("jurisdictions.id"), nullable=False),
        sa.Column("code", sa.String(length=128), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("source_document_id", sa.Integer(), sa.ForeignKey("documents.id"), nullable=True),
        sa.Column("source_section_id", sa.Integer(), sa.ForeignKey("document_sections.id"), nullable=True),
    )
    op.create_table(
        "development_standards",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("jurisdiction_id", sa.Integer(), sa.ForeignKey("jurisdictions.id"), nullable=False),
        sa.Column("zoning_district_id", sa.Integer(), sa.ForeignKey("zoning_districts.id"), nullable=True),
        sa.Column("standard_type", sa.String(length=128), nullable=False),
        sa.Column("value_numeric", sa.Float(), nullable=True),
        sa.Column("value_text", sa.Text(), nullable=True),
        sa.Column("unit", sa.String(length=64), nullable=True),
        sa.Column("condition_text", sa.Text(), nullable=True),
        sa.Column("applies_to_land_use", sa.String(length=255), nullable=True),
        sa.Column("source_document_id", sa.Integer(), sa.ForeignKey("documents.id"), nullable=True),
        sa.Column("source_section_id", sa.Integer(), sa.ForeignKey("document_sections.id"), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False),
    )
    op.create_table(
        "approval_paths",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("jurisdiction_id", sa.Integer(), sa.ForeignKey("jurisdictions.id"), nullable=False),
        sa.Column("land_use_normalized", sa.String(length=255), nullable=True),
        sa.Column("zoning_district_id", sa.Integer(), sa.ForeignKey("zoning_districts.id"), nullable=True),
        sa.Column("approval_type", sa.String(length=64), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("source_document_id", sa.Integer(), sa.ForeignKey("documents.id"), nullable=True),
        sa.Column("source_section_id", sa.Integer(), sa.ForeignKey("document_sections.id"), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False),
    )
    op.create_table(
        "citations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("target_entity_type", sa.String(length=64), nullable=False),
        sa.Column("target_entity_id", sa.Integer(), nullable=False),
        sa.Column("document_id", sa.Integer(), sa.ForeignKey("documents.id"), nullable=True),
        sa.Column("section_id", sa.Integer(), sa.ForeignKey("document_sections.id"), nullable=True),
        sa.Column("quote_text", sa.Text(), nullable=True),
        sa.Column("citation_label", sa.String(length=255), nullable=True),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("url_at_extraction_time", sa.Text(), nullable=True),
    )
    op.create_table(
        "map_layers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("jurisdiction_id", sa.Integer(), sa.ForeignKey("jurisdictions.id"), nullable=False),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("sources.id"), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("layer_type", sa.String(length=64), nullable=True),
        sa.Column("service_url", sa.Text(), nullable=True),
        sa.Column("layer_id", sa.String(length=64), nullable=True),
        sa.Column("geometry_type", sa.String(length=64), nullable=True),
        sa.Column("fields_json", sa.Text(), nullable=True),
        sa.Column("metadata_json", sa.Text(), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "extraction_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("jurisdiction_id", sa.Integer(), sa.ForeignKey("jurisdictions.id"), nullable=False),
        sa.Column("document_id", sa.Integer(), sa.ForeignKey("documents.id"), nullable=True),
        sa.Column("extractor_name", sa.String(length=128), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("facts_created", sa.Integer(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
    )
    op.create_table(
        "extracted_facts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("extraction_run_id", sa.Integer(), sa.ForeignKey("extraction_runs.id"), nullable=True),
        sa.Column("jurisdiction_id", sa.Integer(), sa.ForeignKey("jurisdictions.id"), nullable=False),
        sa.Column("document_id", sa.Integer(), sa.ForeignKey("documents.id"), nullable=True),
        sa.Column("section_id", sa.Integer(), sa.ForeignKey("document_sections.id"), nullable=True),
        sa.Column("fact_type", sa.String(length=128), nullable=False),
        sa.Column("normalized_field", sa.String(length=255), nullable=False),
        sa.Column("value_text", sa.Text(), nullable=True),
        sa.Column("value_numeric", sa.Float(), nullable=True),
        sa.Column("unit", sa.String(length=64), nullable=True),
        sa.Column("conditions_text", sa.Text(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("stale", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("conflict_flag", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "change_history",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("sources.id"), nullable=True),
        sa.Column("artifact_id_old", sa.Integer(), sa.ForeignKey("artifacts.id"), nullable=True),
        sa.Column("artifact_id_new", sa.Integer(), sa.ForeignKey("artifacts.id"), nullable=True),
        sa.Column("document_id_old", sa.Integer(), sa.ForeignKey("documents.id"), nullable=True),
        sa.Column("document_id_new", sa.Integer(), sa.ForeignKey("documents.id"), nullable=True),
        sa.Column("change_type", sa.String(length=64), nullable=False),
        sa.Column("change_summary", sa.Text(), nullable=True),
        sa.Column("detected_at", sa.DateTime(), nullable=False),
    )


def downgrade():
    for table in [
        "citations",
        "change_history",
        "extracted_facts",
        "extraction_runs",
        "map_layers",
        "approval_paths",
        "development_standards",
        "land_use_permissions",
        "zoning_overlays",
        "zoning_districts",
        "document_sections",
        "documents",
        "artifacts",
        "crawl_runs",
        "sources",
        "jurisdictions",
    ]:
        op.drop_table(table)
