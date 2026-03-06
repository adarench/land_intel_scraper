from zoning.db.init_db import create_all
from zoning.db.session import get_session
from zoning.services import discover_jurisdictions
from zoning.webapp.retrieval import get_app_stats, list_jurisdictions, run_query


def test_webapp_retrieval_functions():
    create_all()
    with get_session() as session:
        discover_jurisdictions(session)
        stats = get_app_stats(session)
        assert stats['jurisdictions'] > 0
        jurisdictions = list_jurisdictions(session)
        assert jurisdictions
        result = run_query(session, 'Are townhomes allowed in Eagle Mountain?')
        assert result.answer_markdown
        assert isinstance(result.evidence, list)
