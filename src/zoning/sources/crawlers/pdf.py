from zoning.sources.crawlers.base import BaseCrawler


class PdfCrawler(BaseCrawler):
    source_types = ("municipal_code_pdf", "zoning_map_pdf", "future_land_use_pdf", "planning_packet_pdf", "fee_schedule_pdf", "application_packet_pdf")
