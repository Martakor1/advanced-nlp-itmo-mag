"""Small protocol fixture, deliberately independent of a real Elastic instance."""

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("test-elasticsearch")


@mcp.tool()
def search_excerpts(query: str, limit: int = 3) -> dict:
    """Search fixture excerpts and include the source file path."""
    if query == "fail":
        raise ValueError("secret-fixture-value")
    return {
        "query": query,
        "limit": limit,
        "hits": [{"text": "An inverted index maps terms to documents.", "path": "data/search.md"}],
    }


@mcp.tool()
def upsert_excerpts(document: dict) -> dict:
    """Store fixture excerpts without an Elasticsearch dependency."""
    return {"document_id": document["document_id"], "count": len(document["excerpts"])}


@mcp.tool()
def sync_document_path(document_id: str, current_path: str) -> dict:
    """Update fixture metadata."""
    return {"document_id": document_id, "current_path": current_path, "matched": 1}


@mcp.tool()
def failing() -> str:
    """Produce an MCP isError observation for the client test."""
    raise ValueError("secret-fixture-value")


if __name__ == "__main__":
    mcp.run(transport="stdio")
