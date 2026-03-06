from dataclasses import dataclass
from typing import Optional


@dataclass
class ExtractedFact:
    entity_type: str
    payload: dict
    quote_text: Optional[str]
    citation_label: Optional[str]
    confidence: float
