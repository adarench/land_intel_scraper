from urllib.parse import urlencode, urlparse

from zoning.sources.crawlers.base import BaseCrawler


class ArcGISCrawler(BaseCrawler):
    source_types = ("arcgis_rest",)

    def crawl(self, session, source):
        parsed = urlparse(source.source_url)
        if "f=json" not in parsed.query.lower():
            query = urlencode({"f": "json"})
            source.source_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}?{query}"
        return super().crawl(session, source)
