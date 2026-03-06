from __future__ import annotations

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from sqlalchemy import select

from zoning.models import Source
from zoning.sources.crawlers.base import BaseCrawler


KEYWORD_SOURCE_TYPES = [
    ("community development", "planning_homepage", "html"),
    ("planning", "planning_homepage", "html"),
    ("development services", "planning_homepage", "html"),
    ("zoning map", "zoning_map_pdf", "pdf"),
    ("future land use", "future_land_use_pdf", "pdf"),
    ("land use map", "future_land_use_pdf", "pdf"),
    ("land use code", "municipal_code_pdf", "pdf"),
    ("download city code", "municipal_code_pdf", "pdf"),
    ("city code", "municipal_code_pdf", "pdf"),
    ("adu code", "municipal_code_pdf", "pdf"),
    ("code and requirements", "municipal_code_pdf", "pdf"),
    ("fee schedule", "fee_schedule_pdf", "pdf"),
    ("application packet", "application_packet_pdf", "pdf"),
    ("planning commission agenda", "planning_packet_pdf", "pdf"),
    ("planning commission packet", "planning_packet_pdf", "pdf"),
    ("city council packet", "planning_packet_pdf", "pdf"),
    ("gis", "arcgis_hub", "html"),
    ("maps", "arcgis_hub", "html"),
    ("arcgis/rest/services", "arcgis_rest", "arcgis"),
    ("arcgis", "arcgis_hub", "html"),
    ("municode", "municipal_code_html", "html"),
    ("amlegal", "municipal_code_html", "html"),
    ("book?type=ordinances", "municipal_code_html", "html"),
    ("book?type=landadministrative", "municipal_code_html", "html"),
    ("land development code", "municipal_code_html", "html"),
    ("zoning ordinance", "municipal_code_html", "html"),
    ("code", "municipal_code_html", "html"),
]

TRUSTED_EXTERNAL_DOMAINS = {"codelibrary.amlegal.com", "library.municode.com", "www.codepublishing.com"}
ZONING_RELEVANCE_TERMS = (
    "zoning",
    "land use",
    "development code",
    "development standards",
    "land development",
    "subdivision",
    "ordinance",
    "city code",
    "county code",
    "planning",
    "community development",
    "title 10",
    "title 11",
    "district",
    "overlay",
    "parking",
    "site plan",
    "conditional use",
    "future land use",
    "residential development standards",
    "standards table",
    "table",
    "map",
    "gis",
    "application",
    "fee",
    "requirements",
)
MAX_DISCOVERED_PER_SOURCE = 20
NOT_FOUND_TITLES = ("page not found", "404", "not found")
LOW_VALUE_PATH_TERMS = (
    "/calendar",
    "/events",
    "/news",
    "/privacy",
    "/services",
    "/government-contacts",
    "/humanresources",
    "/auditor",
    "/motorvehicle",
    "/recorder",
    "/trails",
    "/departments",
    "/community",
)


class HtmlCrawler(BaseCrawler):
    source_types = ("official_homepage", "planning_homepage", "municipal_code_html", "arcgis_hub", "other")

    def crawl(self, session, source):
        result = super().crawl(session, source)
        if result.artifact.fetch_success:
            content = self.storage.read_bytes(result.artifact.blob_path_raw)
            discovered = self._discover_child_sources(session, source, content)
            result.crawl_run.artifact_count += discovered
            session.commit()
        return result

    def _discover_child_sources(self, session, source: Source, content: bytes) -> int:
        html = content.decode("utf-8", errors="ignore")
        soup = BeautifulSoup(html, "lxml")
        if is_not_found_page(soup):
            return 0
        source_host = urlparse(source.source_url).netloc
        created = 0
        candidates = discover_link_candidates(source, soup)
        for link in soup.find_all("a", href=True):
            href = link["href"].strip()
            absolute_url = normalize_discovered_url(urljoin(source.source_url, href))
            parsed = urlparse(absolute_url)
            if not parsed.scheme.startswith("http"):
                continue
            source_type, format_type = classify_discovered_url(absolute_url, link.get_text(" ", strip=True))
            if not is_relevant_discovered_source(source_type):
                continue
            if parsed.netloc and source_host and parsed.netloc != source_host and parsed.netloc not in TRUSTED_EXTERNAL_DOMAINS:
                continue
            if is_low_value_candidate(absolute_url):
                continue
            if not is_relevant_to_parent_source(source, absolute_url, link.get_text(" ", strip=True), source_type):
                continue
            candidates.append((absolute_url, source_type, format_type, link.get_text(" ", strip=True)))
        candidates = dedupe_candidates(candidates)
        for absolute_url, source_type, format_type, link_text in candidates[:MAX_DISCOVERED_PER_SOURCE]:
            existing = session.scalar(select(Source).where(Source.jurisdiction_id == source.jurisdiction_id, Source.source_url == absolute_url))
            if existing:
                continue
            session.add(
                Source(
                    jurisdiction_id=source.jurisdiction_id,
                    source_type=source_type,
                    source_url=absolute_url,
                    officiality_status=source.officiality_status,
                    format_type=format_type,
                    title=link_text or absolute_url,
                    description="Discovered from linked HTML source",
                    source_confidence=0.7,
                    crawl_eligibility=True,
                )
            )
            created += 1
        session.commit()
        return created


def classify_discovered_url(url: str, anchor_text: str) -> tuple[str, str]:
    haystack = f"{url} {anchor_text}".lower()
    if "/file/" in url.lower() and any(term in haystack for term in ("code", "ordinance", "requirements", "zoning", "land use", "adu")):
        return "municipal_code_pdf", "pdf"
    for needle, source_type, format_type in KEYWORD_SOURCE_TYPES:
        if needle in haystack:
            return source_type, format_type
    if url.lower().endswith(".pdf"):
        return "other", "pdf"
    return "other", "html"


def is_relevant_discovered_source(source_type: str) -> bool:
    return source_type in {
        "official_homepage",
        "planning_homepage",
        "municipal_code_html",
        "municipal_code_pdf",
        "zoning_map_pdf",
        "future_land_use_pdf",
        "arcgis_rest",
        "arcgis_hub",
        "planning_packet_pdf",
        "fee_schedule_pdf",
        "application_packet_pdf",
    }


def is_relevant_to_parent_source(source: Source, url: str, anchor_text: str, source_type: str) -> bool:
    haystack = f"{url} {anchor_text}".lower()
    if source.source_type == "official_homepage":
        return source_type in {
            "planning_homepage",
            "municipal_code_html",
            "municipal_code_pdf",
            "arcgis_hub",
            "arcgis_rest",
            "zoning_map_pdf",
            "future_land_use_pdf",
        }
    if source.source_type == "planning_homepage":
        return any(term in haystack for term in ZONING_RELEVANCE_TERMS)
    if source.source_type == "municipal_code_html":
        return any(term in haystack for term in ZONING_RELEVANCE_TERMS)
    return True


def dedupe_candidates(candidates):
    seen = set()
    deduped = []
    for candidate in candidates:
        key = candidate[0]
        if key in seen:
            continue
        seen.add(key)
        deduped.append(candidate)
    deduped.sort(key=lambda item: score_candidate(item[0], item[3]), reverse=True)
    return deduped


def score_candidate(url: str, anchor_text: str) -> int:
    haystack = f"{url} {anchor_text}".lower()
    score = 0
    for term in ZONING_RELEVANCE_TERMS:
        if term in haystack:
            score += 1
    if haystack.endswith(".pdf"):
        score += 1
    if "/file/" in haystack:
        score += 2
    if "download city code" in haystack or "land use code" in haystack:
        score += 4
    if "book?type=ordinances" in haystack or "book?type=landadministrative" in haystack:
        score += 4
    if "arcgis/rest/services" in haystack:
        score += 3
    return score


def discover_link_candidates(source: Source, soup: BeautifulSoup):
    candidates = []
    if "codepublishing.com" in source.source_url:
        for node in soup.find_all("input", attrs={"value": True}):
            value = node.get("value", "")
            if not value.startswith("html/"):
                continue
            absolute_url = normalize_discovered_url(urljoin(source.source_url.rstrip("/") + "/", value))
            label = node.find_next("label")
            label_text = label.get_text(" ", strip=True) if label else value
            candidates.append((absolute_url, "municipal_code_html", "html", label_text))
    if "municipalcodeonline.com" in source.source_url or "civicplus" in source.source_url or "county-code.html" in source.source_url:
        for link in soup.find_all("a", href=True):
            href = link["href"].strip()
            if "book?type=" not in href:
                continue
            absolute_url = normalize_discovered_url(urljoin(source.source_url, href))
            label_text = link.get_text(" ", strip=True) or href
            candidates.append((absolute_url, "municipal_code_html", "html", label_text))
    if "municode.com" in source.source_url:
        for link in soup.find_all("a", href=True):
            href = link["href"].strip()
            if "codes/code_of_ordinances" not in href and "codes/" not in href:
                continue
            absolute_url = normalize_discovered_url(urljoin(source.source_url, href))
            label_text = link.get_text(" ", strip=True) or href
            candidates.append((absolute_url, "municipal_code_html", "html", label_text))
    return candidates


def normalize_discovered_url(url: str) -> str:
    if "codepublishing.com" in url and "/#!/" in url:
        base, fragment = url.split("/#!/", 1)
        fragment = fragment.split("#", 1)[0]
        return f"{base}/html/{fragment}"
    if "#" in url:
        return url.split("#", 1)[0]
    return url


def is_not_found_page(soup: BeautifulSoup) -> bool:
    title = soup.title.get_text(" ", strip=True).lower() if soup.title else ""
    if any(term in title for term in NOT_FOUND_TITLES):
        return True
    body_text = soup.get_text(" ", strip=True).lower()[:400]
    return "page not found" in body_text or "404" in body_text


def is_low_value_candidate(url: str) -> bool:
    haystack = url.lower()
    if "arcgis/rest/services" in haystack:
        return False
    parsed = urlparse(url)
    path = parsed.path.lower()
    if "eventid=" in haystack or path.count("/") > 6:
        return True
    segments = [segment for segment in path.split("/") if segment]
    if len(segments) != len(set(segments)):
        return True
    return any(term in haystack for term in LOW_VALUE_PATH_TERMS)
