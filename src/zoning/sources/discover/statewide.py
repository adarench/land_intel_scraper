from __future__ import annotations

from dataclasses import dataclass
import io
import re
from typing import Dict, Iterable, List, Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from pypdf import PdfReader

from zoning.sources.discover.seeds import JurisdictionSeed, PRIORITY_UTAH_JURISDICTIONS
from zoning.utils.http import HttpClient
from zoning.utils.slug import slugify


UTAH_CITY_COUNTY_URL = "https://www.utah.gov/government/cityCounty.html"
ULCT_CITIES_URL = "https://www.ulct.utah.gov/utahs-cities-and-towns/"
TAX_CITY_TOWN_PDF_URL = "https://files.tax.utah.gov/tax/salestax/citytown_alpha.pdf"

KNOWN_METRO_TOWNSHIPS = {
    "Copperton": "Salt Lake",
    "Emigration Canyon": "Salt Lake",
    "Kearns": "Salt Lake",
    "White City": "Salt Lake",
}

EXCLUDED_NON_MUNICIPAL = {
    "Beryl",
    "Garfield",
    "Hill Air Force Base",
    "Ogden Valley",
}
JUNK_LABELS = {
    "Calendar",
    "Contact Us",
    "Twitter",
    "YouTube",
    "Facebook",
    "Instagram",
    "LinkedIn",
    "X",
}


def fetch_statewide_jurisdiction_seeds(http_client: Optional[HttpClient] = None) -> List[JurisdictionSeed]:
    client = http_client or HttpClient()
    utah_html = client.get(UTAH_CITY_COUNTY_URL).content.decode("utf-8", errors="ignore")
    ulct_html = client.get(ULCT_CITIES_URL).content.decode("utf-8", errors="ignore")
    tax_pdf = client.get(TAX_CITY_TOWN_PDF_URL).content
    counties = parse_utah_counties(utah_html)
    utah_cities = parse_utah_cities(utah_html)
    ulct_cities = parse_ulct_cities(ulct_html)
    tax_cities = parse_tax_cities(tax_pdf, list(counties.keys()))
    merged: Dict[str, JurisdictionSeed] = {}

    for county_name, website in counties.items():
        name = f"{county_name} County"
        merged[slugify(name)] = JurisdictionSeed(
            name=name,
            slug=slugify(name),
            type="county",
            county_name=county_name,
            official_website_url=website or "",
        )

    canonical_city_names = set(tax_cities.keys()) | set(KNOWN_METRO_TOWNSHIPS.keys())
    for name in sorted(canonical_city_names):
        if name in EXCLUDED_NON_MUNICIPAL:
            continue
        county_name = (
            tax_cities.get(name, {}).get("county_name")
            or ulct_cities.get(name, {}).get("county_name")
            or utah_cities.get(name, {}).get("county_name")
            or infer_county_from_priority(name)
        )
        website = ulct_cities.get(name, {}).get("official_website_url") or utah_cities.get(name, {}).get("official_website_url") or ""
        raw_label = ulct_cities.get(name, {}).get("raw_label") or utah_cities.get(name, {}).get("raw_label") or name
        jurisdiction_type = infer_jurisdiction_type(name, raw_label)
        normalized_name = normalize_name(name, jurisdiction_type)
        merged[slugify(normalized_name)] = JurisdictionSeed(
            name=normalized_name,
            slug=slugify(normalized_name),
            type=jurisdiction_type,
            county_name=county_name or "",
            official_website_url=website,
        )

    for priority in PRIORITY_UTAH_JURISDICTIONS:
        merged[priority.slug] = priority

    return sorted(merged.values(), key=lambda item: (item.type, item.name))


def parse_utah_counties(html: str) -> Dict[str, str]:
    soup = BeautifulSoup(html, "lxml")
    return _parse_list_under_heading(soup, "Utah Counties")


def parse_utah_cities(html: str) -> Dict[str, Dict[str, str]]:
    soup = BeautifulSoup(html, "lxml")
    raw = _parse_list_under_heading(soup, "Utah Cities")
    result = {}
    for name, website in raw.items():
        clean_name = cleanup_label(name)
        result[clean_name] = {
            "official_website_url": website,
            "county_name": KNOWN_METRO_TOWNSHIPS.get(clean_name, ""),
            "raw_label": name,
        }
    return result


def parse_ulct_cities(html: str) -> Dict[str, Dict[str, str]]:
    soup = BeautifulSoup(html, "lxml")
    heading = soup.find(["h1", "h2"], string=lambda s: s and "Utah’s Cities and Towns" in s)
    if not heading:
        return {}
    result: Dict[str, Dict[str, str]] = {}
    node = heading.find_next_sibling()
    while node:
        if getattr(node, "name", None) in {"h1", "h2"}:
            break
        if getattr(node, "name", None) in {"ul", "ol"}:
            for li in node.find_all("li", recursive=False):
                raw_label = li.get_text(" ", strip=True)
                text = cleanup_label(raw_label)
                if not text or text in {"Home", "Utah’s Cities and Towns"} or text in JUNK_LABELS:
                    continue
                if text in result:
                    continue
                anchor = li.find("a", href=True)
                href = sanitize_href(anchor["href"]) if anchor else ""
                if href and urlparse(href).netloc.endswith("ulct.utah.gov"):
                    continue
                result[text] = {
                    "official_website_url": href,
                    "county_name": infer_county_from_priority(text),
                    "raw_label": raw_label,
                }
        node = node.find_next_sibling()
    return result


def parse_tax_cities(pdf_bytes: bytes, county_names: List[str]) -> Dict[str, Dict[str, str]]:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    lines: List[str] = []
    for page in reader.pages:
        lines.extend([line.strip() for line in (page.extract_text() or "").splitlines() if line.strip()])
    result: Dict[str, Dict[str, str]] = {}
    skip_labels = {"City/Town County Code", "Alphabetical Listing of All Utah Cities/Towns", "With Corresponding County"}
    county_pattern = "|".join(re.escape(name + " County") for name in sorted(county_names, key=len, reverse=True))
    pattern = re.compile(rf"^(?P<city>.+?) (?P<county>{county_pattern}) (?P<code>\d{{5}})$")
    for line in lines:
        line = line.replace("Alphabetical Listing of All Utah Cities/Towns", "").strip()
        if not line or line in skip_labels:
            continue
        match = pattern.match(line)
        if not match:
            continue
        city = cleanup_label(match.group("city"))
        county_line = match.group("county")
        if city.endswith("County") or city in {
            "Cache Valley Transit",
            "UT Data Ctr UT Co",
            "Bluffdale South",
            "Draper South",
            "Bryce Canyon",
            "Falcon Hill Clearfield",
            "Falcon Hill Davis",
            "Falcon Hill Riverdale",
            "Falcon Hill Roy",
            "Falcon Hill Sunset",
            "Inland Port Magna",
            "Inland Port Salt Lake City",
            "Inland Port Salt Lake Cnty",
            "Inland Port West Valley",
            "Lakepoint Transit",
            "Military Rec - GAEC PID",
            "Military Rec - MWR Hotel",
            "Military Rec-Hideout",
            "Military Rec-Park City",
            "Military Rec-Wasatch",
            "Park City East",
            "Santaquin South",
            "Erda City West",
        }:
            continue
        normalized_city = cleanup_label(city.replace(" City", "").replace(" Town", "").replace(" Township", ""))
        result[normalized_city] = {"county_name": county_line.replace(" County", ""), "raw_label": city}
    return result


def _parse_list_under_heading(soup: BeautifulSoup, heading_text: str) -> Dict[str, str]:
    heading = soup.find(["h2", "h3"], string=lambda s: s and heading_text in s)
    if not heading:
        return {}
    items: Dict[str, str] = {}
    node = heading.find_next_sibling()
    while node:
        if getattr(node, "name", None) in {"h2", "h3"}:
            break
        if getattr(node, "name", None) in {"ul", "ol"}:
            for li in node.find_all("li", recursive=False):
                text = cleanup_label(li.get_text(" ", strip=True))
                href = ""
                anchor = li.find("a", href=True)
                if anchor:
                    href = sanitize_href(anchor["href"])
                if text and text not in items:
                    items[text] = href
        node = node.find_next_sibling()
    return items


def cleanup_label(label: str) -> str:
    cleaned = " ".join(label.replace("*", "").replace(">", "").split())
    replacements = {
        "Brighton, Town of": "Brighton",
        "Boulder Town": "Boulder",
        "Fruit Heights City": "Fruit Heights",
        "Harrisville City": "Harrisville",
        "Heber": "Heber City",
        "Hooper City": "Hooper",
        "Huntsville Town": "Huntsville",
        "Midvale City": "Midvale",
        "Monroe City": "Monroe",
        "Morgan City": "Morgan",
        "Mt. Pleasant": "Mount Pleasant",
        "Naples City": "Naples",
        "Nephi City": "Nephi",
        "Nibley City": "Nibley",
        "Oakley City": "Oakley",
        "Pleasant View City": "Pleasant View",
        "Providence City": "Providence",
        "Riverdale City": "Riverdale",
        "Roy City": "Roy",
        "Snowville Town": "Snowville",
        "Uinta City": "Uintah",
        "Washington City": "Washington",
        "West Valley": "West Valley City",
    }
    return replacements.get(cleaned, cleaned)


def sanitize_href(href: str) -> str:
    href = href.strip()
    if not href or href in {"http:", "https:"}:
        return ""
    href = href.lstrip("f")
    if href.startswith("//"):
        href = "https:" + href
    elif not urlparse(href).scheme:
        href = "https://" + href
    return href.rstrip("/")


def infer_jurisdiction_type(name: str, raw_label: str = "") -> str:
    if name.endswith(" County"):
        return "county"
    if name in KNOWN_METRO_TOWNSHIPS:
        return "metro_township"
    if "City" in raw_label or name in {priority.name for priority in PRIORITY_UTAH_JURISDICTIONS if priority.type == "city"}:
        return "city"
    if "Town" in raw_label:
        return "town"
    return "city"


def normalize_name(name: str, jurisdiction_type: str) -> str:
    if jurisdiction_type == "county" or name.endswith(" County"):
        return name if name.endswith(" County") else f"{name} County"
    if jurisdiction_type == "metro_township" and not name.endswith(" Metro Township"):
        return f"{name} Metro Township"
    return name


def infer_county_from_priority(name: str) -> str:
    for seed in PRIORITY_UTAH_JURISDICTIONS:
        if seed.name == name or cleanup_label(seed.name) == cleanup_label(name):
            return seed.county_name
    if name in KNOWN_METRO_TOWNSHIPS:
        return KNOWN_METRO_TOWNSHIPS[name]
    return ""
