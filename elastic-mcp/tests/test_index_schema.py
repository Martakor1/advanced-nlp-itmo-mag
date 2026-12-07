import json
from importlib.resources import files


def test_schema_includes_complete_persistent_excerpt():
    definition = json.loads(
        files("elastic_mcp.adapter.out.index_schema").joinpath("v1.json").read_text(encoding="utf-8")
    )
    assert set(definition["mappings"]["properties"]) >= {
        "excerpt_id",
        "document_id",
        "current_path",
        "title",
        "category",
        "text",
        "start_line",
        "end_line",
        "content_hash",
        "indexed_at",
    }
