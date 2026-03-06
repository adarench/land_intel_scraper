from sqlalchemy import select

from zoning.db.init_db import create_all
from zoning.db.session import get_session
from zoning.models import Jurisdiction, Source
from zoning.services import discover_jurisdictions


def test_discover_jurisdictions_seeds_registry():
    create_all()
    with get_session() as session:
        result = discover_jurisdictions(session)
        assert result["jurisdictions_created"] >= 1
        jurisdictions = list(session.scalars(select(Jurisdiction)))
        assert jurisdictions
        sources = list(session.scalars(select(Source)))
        assert sources
