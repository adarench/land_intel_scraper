# Zoning Coverage Increase Plan

## Scope
- Increase extraction coverage for 10 Utah municipalities with focus on:
- GIS zoning layers
- Parcel layers
- Overlay/restriction layers
- Structured zoning outputs and document packaging

## Success Criteria
- [x] Run `zoning run zoning-data` for the 10 target municipalities.
- [x] Improve GIS layer coverage versus prior baseline (prior: mostly `gis_layers=0`).
- [x] Keep generated package structure valid per city:
- `zoning_layers.geojson`
- `parcel_layers.geojson`
- `overlays.geojson`
- `zoning_code.json`
- `documents/`
- [x] Verify tests pass for updated discovery/export logic.

## Implementation Plan
- [x] Add stronger ArcGIS discovery from portal/hub URLs.
- [x] Extract service URLs from ArcGIS web maps (`/data` JSON operational layers).
- [x] Canonicalize/filter ArcGIS URLs to remove non-service noise.
- [x] Improve layer/service querying and fallbacks for GeoJSON extraction.
- [x] Add regression tests for portal/webmap discovery.
- [x] Run 10-city export and capture measured results.

## Progress
- [x] In progress

## Review
- Added GIS-first harvester command and strategy implementation:
- `zoning run gis-first-harvest`
- Output sample (3-city concurrent run): `zoning_dataset_sample/coverage_summary.json`
- Output full 10-city run: `zoning_dataset_v4/coverage_summary.json`
- 10-city GIS-first coverage result: `cities_with_zoning_layers=6/10` (`60.0%`) with `total_zoning_layers=8`, `total_overlay_layers=3`, `total_features=625`.
- Tests: `tests/test_zoning_data_export.py` and `tests/test_gis_first_harvest.py` passing.
- Remaining gap to target (`>90%`) requires stronger city-boundary validation and county-specific source enrichment for cities currently at zero.

## Review Update (Coverage Lift)
- Expanded ArcGIS candidate discovery:
- city-name variants and `Feature Layer` item types
- county fallback item search and county portal seeds
- portal/service enumeration including nested ArcGIS folders
- deeper WebMap traversal (`operationalLayers`, tables, basemap layers)
- Improved validation and boundary logic:
- city boundary search with multiple query patterns
- geocoder bbox fallback from ArcGIS World Geocoder
- regex city-name matching to avoid false positives like `Lehi` vs `Lehigh`
- county-level acceptance fallback when city boundary is unavailable
- Performance and payload controls:
- ArcGIS direct HTTP client in harvester to avoid global per-domain crawl throttling
- bounded layer URL expansion and reduced geometry precision/feature counts
- Verification:
- Targeted zero-city rerun: `zoning_dataset_v6/coverage_summary.json` reached 4/4 cities with zoning layers.
- Full 10-city benchmark: `zoning_dataset_v7/coverage_summary.json`
- `cities_with_zoning_layers=10/10` (`100.0%`)
- `total_zoning_layers=370`, `total_overlay_layers=13`, `total_features=30193`
- Tests: `.venv/bin/pytest -q tests/test_gis_first_harvest.py tests/test_zoning_data_export.py` passed (10 tests).

## Review Update (LLM Triage Layer)
- Implemented two-stage loose-recall workflow in GIS-first harvester:
- `raw_layers/layer_manifest.json` and `raw_layers/all_layers.geojson` for broad candidate retention.
- `llm_scored/layer_manifest_scored.json` with LLM labels:
  - `core_zoning`, `overlay_regulatory`, `parcel`, `likely_noise`, `uncertain`
- `zoning_query_ready/` outputs for query-serving:
  - `core_zoning.geojson`, `overlay_regulatory.geojson`, `parcel.geojson`, `uncertain_or_noise.geojson`
- Added fallback heuristic scoring when LLM is unavailable.
- Added CLI toggle: `--llm-score/--no-llm-score`.
- Added/updated tests in `tests/test_gis_first_harvest.py`; full targeted suite now passes:
  - `.venv/bin/pytest -q tests/test_gis_first_harvest.py tests/test_zoning_data_export.py` => 12 passed.
- Verified end-to-end on Lehi sample run:
  - `zoning_dataset_v8_sample/lehi/` contains all new artifact folders/files.
