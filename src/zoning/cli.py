from pathlib import Path
from typing import Optional

import typer
from sqlalchemy import select

import json

from zoning.audit.reports import missing_zoning_map, stale_sources, statewide_coverage_gaps
from zoning.db.init_db import create_all
from zoning.db.session import get_session
from zoning.exports.reports import export_coverage_report, export_source_registry, export_statewide_extraction_summary
from zoning.exports.gis_first_harvest import run_gis_first_harvest
from zoning.exports.zoning_data import default_utah_municipality_slugs, run_zoning_data_package
from zoning.models import Source
from zoning.services import (
    crawl_jurisdiction,
    crawl_source,
    discover_jurisdictions,
    export_jurisdiction_summary,
    extract_jurisdiction,
    parse_artifact,
    parse_jurisdiction,
    run_jurisdiction_pipeline,
    run_statewide_pipeline,
    parse_statewide,
    extract_statewide,
    crawl_statewide,
)
from zoning.webapp.server import serve as serve_webapp

app = typer.Typer(help="Utah zoning intelligence lake CLI")
db_app = typer.Typer()
crawl_app = typer.Typer()
parse_app = typer.Typer()
extract_app = typer.Typer()
export_app = typer.Typer()
audit_app = typer.Typer()
run_app = typer.Typer()
web_app = typer.Typer()

app.add_typer(db_app, name="db")
app.add_typer(crawl_app, name="crawl")
app.add_typer(parse_app, name="parse")
app.add_typer(extract_app, name="extract")
app.add_typer(export_app, name="export")
app.add_typer(audit_app, name="audit")
app.add_typer(run_app, name="run")
app.add_typer(web_app, name="app")


@db_app.command("init")
def db_init():
    create_all()
    typer.echo("database initialized")


@crawl_app.command("discover-jurisdictions")
def crawl_discover_jurisdictions():
    with get_session() as session:
        result = discover_jurisdictions(session)
        typer.echo(result)


@crawl_app.command("discover-statewide")
def crawl_discover_statewide():
    with get_session() as session:
        result = discover_jurisdictions(session, statewide=True)
        typer.echo(result)


@crawl_app.command("jurisdiction")
def crawl_jurisdiction_cmd(slug: str = typer.Option(..., "--slug"), max_depth: int = typer.Option(1, "--max-depth")):
    with get_session() as session:
        artifacts = crawl_jurisdiction(session, slug, max_depth=max_depth)
        typer.echo(f"crawled {len(artifacts)} artifacts for {slug}")


@crawl_app.command("statewide")
def crawl_statewide_cmd(max_depth: int = typer.Option(1, "--max-depth")):
    with get_session() as session:
        result = crawl_statewide(session, max_depth=max_depth)
        typer.echo(result)


@crawl_app.command("source")
def crawl_source_cmd(source_id: int = typer.Option(..., "--source-id")):
    with get_session() as session:
        source = session.get(Source, source_id)
        artifact = crawl_source(session, source)
        typer.echo(f"artifact {artifact.id}")


@parse_app.command("artifact")
def parse_artifact_cmd(artifact_id: int = typer.Option(..., "--artifact-id")):
    with get_session() as session:
        document = parse_artifact(session, artifact_id)
        typer.echo(f"document {document.id}")


@parse_app.command("jurisdiction")
def parse_jurisdiction_cmd(slug: str = typer.Option(..., "--slug")):
    with get_session() as session:
        documents = parse_jurisdiction(session, slug)
        typer.echo(f"parsed {len(documents)} documents")


@parse_app.command("statewide")
def parse_statewide_cmd():
    with get_session() as session:
        result = parse_statewide(session)
        typer.echo(result)


@extract_app.command("jurisdiction")
def extract_jurisdiction_cmd(slug: str = typer.Option(..., "--slug")):
    with get_session() as session:
        result = extract_jurisdiction(session, slug)
        typer.echo(result)


@extract_app.command("statewide")
def extract_statewide_cmd():
    with get_session() as session:
        result = extract_statewide(session)
        typer.echo(result)


@export_app.command("statewide-source-registry")
def export_statewide_source_registry(output_dir: Path = Path("./exports")):
    with get_session() as session:
        csv_path, json_path = export_source_registry(session, output_dir)
        typer.echo(f"{csv_path}\n{json_path}")


@export_app.command("jurisdiction-summary")
def export_jurisdiction_summary_cmd(slug: str = typer.Option(..., "--slug"), output_dir: Path = Path("./exports")):
    with get_session() as session:
        path = export_jurisdiction_summary(session, slug, output_dir)
        typer.echo(path)


@export_app.command("extraction-coverage")
def export_extraction_coverage_cmd(output_dir: Path = Path("./exports")):
    with get_session() as session:
        path = export_coverage_report(session, output_dir)
        typer.echo(path)


@export_app.command("statewide-extraction-summary")
def export_statewide_extraction_summary_cmd(output_dir: Path = Path("./exports")):
    with get_session() as session:
        path = export_statewide_extraction_summary(session, output_dir)
        typer.echo(path)


@audit_app.command("missing-zoning-map")
def audit_missing_zoning_map():
    with get_session() as session:
        items = missing_zoning_map(session)
        typer.echo("\n".join(j.slug for j in items))


@audit_app.command("stale-sources")
def audit_stale_sources():
    with get_session() as session:
        items = stale_sources(session)
        typer.echo("\n".join(str(s.id) for s in items))


@audit_app.command("extraction-coverage")
def audit_extraction_coverage(output_dir: Path = Path("./exports")):
    with get_session() as session:
        path = export_coverage_report(session, output_dir)
        typer.echo(path)


@audit_app.command("statewide-coverage")
def audit_statewide_coverage():
    with get_session() as session:
        typer.echo(json.dumps(statewide_coverage_gaps(session), indent=2))


@run_app.command("jurisdiction")
def run_jurisdiction_cmd(
    slug: str = typer.Option(..., "--slug"),
    max_depth: int = typer.Option(1, "--max-depth"),
    output_dir: Path = typer.Option(Path("./exports"), "--output-dir"),
):
    with get_session() as session:
        result = run_jurisdiction_pipeline(session, slug, max_depth=max_depth, output_dir=output_dir)
        typer.echo(result)


@run_app.command("statewide")
def run_statewide_cmd(
    max_depth: int = typer.Option(1, "--max-depth"),
    output_dir: Path = typer.Option(Path("./exports"), "--output-dir"),
):
    with get_session() as session:
        result = run_statewide_pipeline(session, max_depth=max_depth, output_dir=output_dir)
        typer.echo(result)


@run_app.command("zoning-data")
def run_zoning_data_cmd(
    slug: Optional[list[str]] = typer.Option(None, "--slug"),
    limit: int = typer.Option(10, "--limit"),
    max_depth: int = typer.Option(1, "--max-depth"),
    output_dir: Path = typer.Option(Path("./zoning_data"), "--output-dir"),
    skip_crawl: bool = typer.Option(False, "--skip-crawl"),
    export_only: bool = typer.Option(False, "--export-only"),
):
    with get_session() as session:
        selected = slug or default_utah_municipality_slugs(session, limit=limit)
        result = run_zoning_data_package(
            session,
            slugs=selected,
            output_root=output_dir,
            max_depth=max_depth,
            crawl=not skip_crawl,
            run_parse_extract=not export_only,
        )
        typer.echo(result)


@run_app.command("gis-first-harvest")
def run_gis_first_harvest_cmd(
    output_dir: Path = typer.Option(Path("./zoning_dataset"), "--output-dir"),
    max_cities: Optional[int] = typer.Option(None, "--max-cities"),
    slug: Optional[list[str]] = typer.Option(None, "--slug"),
    max_workers: int = typer.Option(6, "--max-workers"),
    llm_score: bool = typer.Option(True, "--llm-score/--no-llm-score"),
):
    with get_session() as session:
        result = run_gis_first_harvest(
            session=session,
            output_root=output_dir,
            max_cities=max_cities,
            city_slugs=slug,
            max_workers=max_workers,
            llm_scoring=llm_score,
        )
        typer.echo(result)


@web_app.command("serve")
def serve_webapp_cmd(
    host: str = typer.Option("127.0.0.1", "--host"),
    port: int = typer.Option(8787, "--port"),
):
    serve_webapp(host=host, port=port)


if __name__ == "__main__":
    app()
