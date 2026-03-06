from typing import Optional

from zoning.sources.crawlers.arcgis import ArcGISCrawler
from zoning.sources.crawlers.html import HtmlCrawler
from zoning.sources.crawlers.pdf import PdfCrawler
from zoning.storage.base import StorageBackend
from zoning.utils.http import HttpClient


def get_crawlers(storage: StorageBackend, http_client: Optional[HttpClient] = None):
    return [
        HtmlCrawler(storage=storage, http_client=http_client),
        PdfCrawler(storage=storage, http_client=http_client),
        ArcGISCrawler(storage=storage, http_client=http_client),
    ]


def get_crawler_for(source_type: str, storage: StorageBackend, http_client: Optional[HttpClient] = None):
    for crawler in get_crawlers(storage, http_client=http_client):
        if crawler.supports(source_type):
            return crawler
    return HtmlCrawler(storage=storage, http_client=http_client)
