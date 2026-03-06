from sqlalchemy import select

from zoning.models import Jurisdiction, Source
from zoning.exports.reports import compute_jurisdiction_coverage


def stale_sources(session):
    return list(session.scalars(select(Source).where(Source.active.is_(True), Source.last_seen_at.is_(None))))


def missing_zoning_map(session):
    return list(session.scalars(select(Jurisdiction).where(Jurisdiction.zoning_map_url.is_(None))))


def statewide_coverage_gaps(session):
    gaps = []
    for jurisdiction in session.scalars(select(Jurisdiction).order_by(Jurisdiction.name)):
        coverage = compute_jurisdiction_coverage(session, jurisdiction)
        missing = [key for key, value in coverage.items() if key.endswith("_found") or key.endswith("_extracted") if value == "no"]
        if missing:
            gaps.append({"jurisdiction": jurisdiction.name, "missing": missing})
    return gaps
