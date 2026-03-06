# Parsing Strategy

HTML:
- retain heading-driven chunks
- use `trafilatura` cleanup but keep fallback raw text extraction

PDF:
- parse page-by-page with `pypdf`
- preserve page numbers in `document_sections`

ArcGIS:
- store service metadata as normalized JSON and a text summary
