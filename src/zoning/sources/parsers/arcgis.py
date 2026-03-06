import json

from zoning.sources.parsers.base import BaseParser, ParsedDocument, ParsedSection


class ArcGISParser(BaseParser):
    def supports(self, artifact) -> bool:
        return artifact.blob_path_raw.endswith(".json") or "json" in (artifact.content_type or "")

    def parse(self, content: bytes, source_type: str) -> ParsedDocument:
        payload = json.loads(content.decode("utf-8"))
        lines = []
        for key in ("serviceDescription", "mapName", "description", "copyrightText"):
            if payload.get(key):
                lines.append(f"{key}: {payload[key]}")
        layers = payload.get("layers", [])
        if layers:
            layer_lines = [f"{layer.get('id')}: {layer.get('name')}" for layer in layers]
            lines.append("layers:\n" + "\n".join(layer_lines))
        fields = payload.get("fields", [])
        if fields:
            field_lines = [f"{field.get('name')}: {field.get('type')}" for field in fields]
            lines.append("fields:\n" + "\n".join(field_lines))
        text = "\n".join(lines) or json.dumps(payload, indent=2)
        return ParsedDocument(
            title=payload.get("mapName") or source_type,
            document_type=source_type,
            text=text,
            sections=[ParsedSection(payload.get("mapName"), 1, text, "arcgis/0")],
            metadata={"format": "arcgis_json", "layer_count": len(layers), "layers": layers, "fields": fields},
        )
