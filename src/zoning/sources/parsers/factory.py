from zoning.sources.parsers.arcgis import ArcGISParser
from zoning.sources.parsers.html import HtmlParser
from zoning.sources.parsers.pdf import PdfParser


def get_parsers():
    return [HtmlParser(), PdfParser(), ArcGISParser()]


def get_parser_for(artifact):
    for parser in get_parsers():
        if parser.supports(artifact):
            return parser
    return HtmlParser()
