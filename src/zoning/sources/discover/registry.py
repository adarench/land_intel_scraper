from __future__ import annotations

from sqlalchemy import select

from zoning.models import Jurisdiction, Source
from zoning.sources.discover.seeds import PRIORITY_UTAH_JURISDICTIONS
from zoning.sources.discover.statewide import fetch_statewide_jurisdiction_seeds


def seed_jurisdictions(session, seeds=None) -> int:
    created = 0
    active_seeds = seeds or PRIORITY_UTAH_JURISDICTIONS
    for seed in active_seeds:
        existing = session.scalar(select(Jurisdiction).where(Jurisdiction.slug == seed.slug))
        if existing:
            continue
        jurisdiction = Jurisdiction(
            slug=seed.slug,
            name=seed.name,
            type=seed.type,
            county_name=seed.county_name,
            state_code="UT",
            official_website_url=seed.official_website_url,
            planning_url=seed.planning_url,
            code_url=seed.code_url,
            gis_url=seed.gis_url,
            zoning_map_url=seed.zoning_map_url,
            future_land_use_url=seed.future_land_use_url,
        )
        session.add(jurisdiction)
        created += 1
    session.commit()
    return created


def seed_statewide_jurisdictions(session, http_client=None) -> int:
    seeds = fetch_statewide_jurisdiction_seeds(http_client=http_client)
    return seed_jurisdictions(session, seeds=seeds)


def seed_sources_for_jurisdiction(session, jurisdiction: Jurisdiction) -> int:
    created = 0
    source_specs = [
        ("official_homepage", jurisdiction.official_website_url, "html"),
        ("planning_homepage", jurisdiction.planning_url, "html"),
        ("municipal_code_html", jurisdiction.code_url, "html"),
        ("arcgis_hub", jurisdiction.gis_url, "html"),
        ("zoning_map_pdf", jurisdiction.zoning_map_url, "pdf"),
        ("future_land_use_pdf", jurisdiction.future_land_use_url, "pdf"),
    ]
    for source_type, url, format_type in source_specs:
        if not url:
            continue
        if source_type == "planning_homepage" and url == jurisdiction.official_website_url:
            continue
        existing = session.scalar(select(Source).where(Source.jurisdiction_id == jurisdiction.id, Source.source_url == url))
        if existing:
            continue
        session.add(
            Source(
                jurisdiction_id=jurisdiction.id,
                source_type=source_type,
                source_url=url,
                format_type=format_type,
                officiality_status="official",
                source_confidence=0.9,
                crawl_eligibility=True,
                title=f"{jurisdiction.name} {source_type}",
            )
        )
        created += 1
    session.commit()
    return created
