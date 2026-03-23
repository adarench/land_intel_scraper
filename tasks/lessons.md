# Lessons

## 2026-03-11

### User correction pattern
- User requested stronger coverage and explicit operating discipline.

### Rules to prevent repeat
- For coverage-oriented scraping tasks, do not stop at first successful run if coverage metrics are poor.
- Always report and optimize against concrete KPIs (`gis_layers`, extracted districts/standards, document yield) for target jurisdictions.
- Use plan-first execution for multi-step ingestion improvements and include explicit verification steps.
- Prefer high-signal municipality selection (priority target list) over alphabetical defaults when user asks for a representative test set.
- If GIS/network coverage appears as zero, verify whether the run executed with restricted networking before concluding discovery failed.
- Defensively handle ArcGIS metadata nullability (`None` for layer metadata/extent) to avoid pipeline crashes mid-run.
