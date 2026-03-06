from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from zoning.models import Artifact


@dataclass
class ParsedSection:
    heading: Optional[str]
    heading_level: Optional[int]
    body_text: str
    section_path: str
    section_number: Optional[str] = None
    page_start: Optional[int] = None
    page_end: Optional[int] = None


@dataclass
class ParsedDocument:
    title: str
    document_type: str
    text: str
    sections: list[ParsedSection]
    metadata: dict


class BaseParser:
    def supports(self, artifact: Artifact) -> bool:
        raise NotImplementedError

    def parse(self, content: bytes, source_type: str) -> ParsedDocument:
        raise NotImplementedError
