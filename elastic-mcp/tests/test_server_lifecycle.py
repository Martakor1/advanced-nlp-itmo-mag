from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from elastic_mcp.adapter.in_ import server


@pytest.mark.parametrize("transport", ["stdio", "streamable-http"])
async def test_client_is_closed_when_transport_fails(transport, monkeypatch):
    repository = SimpleNamespace(close=AsyncMock())
    monkeypatch.setattr(server, "ElasticRepository", Mock(return_value=repository))
    runner = AsyncMock(side_effect=RuntimeError("transport stopped"))
    mcp = SimpleNamespace(run_stdio_async=runner, streamable_http_app=Mock(return_value=object()))
    monkeypatch.setattr(server, "create_server", Mock(return_value=mcp))
    monkeypatch.setattr(server.uvicorn, "Config", Mock())
    monkeypatch.setattr(server.uvicorn, "Server", Mock(return_value=SimpleNamespace(serve=runner)))
    settings = SimpleNamespace(
        url="http://localhost:9200",
        index="test",
        authorization="",
        timeout=10,
        host="127.0.0.1",
        port=8000,
        transport=transport,
    )
    with pytest.raises(RuntimeError, match="transport stopped"):
        await server._run(settings)
    repository.close.assert_awaited_once()
