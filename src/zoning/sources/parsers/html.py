from bs4 import BeautifulSoup

from zoning.sources.parsers.base import BaseParser, ParsedDocument, ParsedSection


class HtmlParser(BaseParser):
    def supports(self, artifact) -> bool:
        return (artifact.content_type or "").startswith("text/html") or artifact.blob_path_raw.endswith(".html")

    def parse(self, content: bytes, source_type: str) -> ParsedDocument:
        html = content.decode("utf-8", errors="ignore")
        soup = BeautifulSoup(html, "lxml")
        title = (soup.title.string if soup.title and soup.title.string else source_type).strip()
        try:
            import trafilatura

            cleaned = trafilatura.extract(html, include_links=True, include_tables=True) or soup.get_text("\n", strip=True)
        except ModuleNotFoundError:
            cleaned = soup.get_text("\n", strip=True)
        sections: list[ParsedSection] = []
        current_heading = title
        chunk = []
        index = 0
        for element in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "tr"]):
            name = element.name.lower()
            text = element.get_text(" ", strip=True)
            if not text:
                continue
            if name.startswith("h"):
                if chunk:
                    sections.append(ParsedSection(current_heading, int(name[1]), "\n".join(chunk), f"html/{index}"))
                    index += 1
                    chunk = []
                current_heading = text
            else:
                chunk.append(text)
        if chunk:
            sections.append(ParsedSection(current_heading, None, "\n".join(chunk), f"html/{index}"))
        if not sections:
            sections = [ParsedSection(title, 1, cleaned, "html/0")]
        return ParsedDocument(title=title, document_type=source_type, text=cleaned, sections=sections, metadata={"format": "html"})
