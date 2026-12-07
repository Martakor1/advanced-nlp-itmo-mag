"""Exercise the real SDK/async_bulk using a deterministic node, without sockets."""

import httpx
from elastic_transport import ApiResponseMeta, BaseAsyncNode, HttpHeaders
from elastic_transport._node._base import NodeApiResponse
from elasticsearch import AsyncElasticsearch
from elasticsearch.exceptions import ConnectionTimeout

from elastic_mcp.adapter.out.elastic_repository import ElasticRepository

clients = []


def repository(handler, index="test"):
    class TestNode(BaseAsyncNode):
        async def perform_request(self, method, target, body=None, headers=None, **kwargs):
            request = httpx.Request(
                method, "http://elastic" + target, content=body, headers=headers
            )
            try:
                response = handler(request)
            except httpx.TimeoutException:
                raise ConnectionTimeout("secret") from None
            response_headers = HttpHeaders(
                {**response.headers, "x-elastic-product": "Elasticsearch"}
            )
            return NodeApiResponse(
                ApiResponseMeta(response.status_code, "1.1", response_headers, 0, self.config),
                response.content,
            )

        async def close(self):
            pass

    client = AsyncElasticsearch("http://elastic:9200", node_class=TestNode, max_retries=0)
    clients.append(client)
    return ElasticRepository("http://elastic", index, client=client)
