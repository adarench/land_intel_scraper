from zoning.db.init_db import create_all
from zoning.db.session import get_session
import json

from zoning.exports.reports import export_coverage_report, export_source_registry, export_statewide_extraction_summary
from zoning.services import discover_jurisdictions


def test_exports(tmp_path):
    create_all()
    with get_session() as session:
        discover_jurisdictions(session)
        csv_path, json_path = export_source_registry(session, tmp_path)
        coverage_path = export_coverage_report(session, tmp_path)
        summary_path = export_statewide_extraction_summary(session, tmp_path)
        assert csv_path.exists()
        assert json_path.exists()
        assert coverage_path.exists()
        assert summary_path.exists()
        summary = json.loads(summary_path.read_text())
        assert "platform_breakdown" in summary
        assert "by_platform_family" in summary["platform_breakdown"]
