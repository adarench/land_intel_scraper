from zoning.sources.parsers.base import BaseParser, ParsedDocument, ParsedSection


class PdfParser(BaseParser):
    def supports(self, artifact) -> bool:
        return (artifact.content_type or "").endswith("/pdf") or artifact.blob_path_raw.endswith(".pdf")

    def parse(self, content: bytes, source_type: str) -> ParsedDocument:
        import io
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
        sections: list[ParsedSection] = []
        pages = []
        for index, page in enumerate(reader.pages, start=1):
            text = page.extract_text() or ""
            pages.append(text)
            sections.append(
                ParsedSection(
                    heading=f"Page {index}",
                    heading_level=1,
                    body_text=text,
                    section_path=f"pdf/{index}",
                    page_start=index,
                    page_end=index,
                )
            )
        text = "\n\n".join(pages)
        return ParsedDocument(
            title=(reader.metadata.title if reader.metadata and reader.metadata.title else source_type),
            document_type=source_type,
            text=text,
            sections=sections,
            metadata={"format": "pdf", "page_count": len(reader.pages)},
        )
