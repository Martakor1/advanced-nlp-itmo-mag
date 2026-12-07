"""Elasticsearch adapter using the official asynchronous client."""

import json
from collections.abc import Iterator
from contextlib import contextmanager

from elasticsearch import ApiError, AsyncElasticsearch
from elasticsearch.exceptions import ConnectionError, ConnectionTimeout, SerializationError
from elasticsearch.helpers import BulkIndexError, async_bulk

from elastic_mcp.core.excerpt import Excerpt
from elastic_mcp.core.storage_error import StorageError


class ElasticRepository:
    def __init__(
        self,
        url: str,
        index: str,
        *,
        authorization: str = "",
        timeout: float = 10,
        client: AsyncElasticsearch | None = None,
    ) -> None:
        self._index = index
        self._client = (
            client
            if client is not None
            else AsyncElasticsearch(
                url,
                headers={"Authorization": authorization} if authorization else {},
                request_timeout=timeout,
                max_retries=0,
                retry_on_timeout=False,
            )
        )

    async def close(self) -> None:
        """Release the client's connection pool at server shutdown."""
        await self._client.close()

    @staticmethod
    @contextmanager
    def _operation() -> Iterator[None]:
        """Translate provider errors without leaking credentials or excerpt payloads."""
        try:
            yield
        except ConnectionTimeout:
            raise StorageError("Elasticsearch request timed out; retry is safe") from None
        except BulkIndexError:
            raise StorageError("Some excerpts were not stored; retry the same request") from None
        except ApiError as exc:
            raise StorageError(f"Elasticsearch returned HTTP {exc.status_code}") from None
        except (ConnectionError, SerializationError):
            raise StorageError("Elasticsearch is unavailable or returned invalid JSON") from None

    @staticmethod
    def _checked(body: dict) -> dict:
        if (
            body.get("errors")
            or body.get("failures")
            or body.get("version_conflicts")
            or body.get("timed_out")
            or body.get("_shards", {}).get("failed", 0)
        ):
            raise StorageError("Elasticsearch operation incomplete; retry the same request")
        return body

    async def upsert(self, excerpts: list[Excerpt]) -> dict:
        """Replace the excerpt set of one document version using domain entities."""
        if not excerpts:
            raise ValueError("Expected a nonempty excerpt list")
        first_excerpt = excerpts[0]
        identity = (
            first_excerpt.document_id,
            first_excerpt.content_hash,
            first_excerpt.current_path,
            first_excerpt.title,
            first_excerpt.category,
        )
        if any(
            (e.document_id, e.content_hash, e.current_path, e.title, e.category) != identity
            for e in excerpts
        ):
            raise ValueError("Excerpts must belong to one document version and share metadata")
        if len({e.excerpt_id for e in excerpts}) != len(excerpts):
            raise ValueError("Duplicate excerpt IDs")

        with self._operation():
            excerpt_records = {e.excerpt_id: e.model_dump(mode="json") for e in excerpts}
            actions = [
                {"_op_type": "index", "_index": self._index, "_id": identifier, "_source": record}
                for identifier, record in excerpt_records.items()
            ]
            success, _ = await async_bulk(
                self._client,
                actions,
                refresh="wait_for",
                raise_on_error=True,
                max_retries=0,
            )
            if success != len(excerpt_records):
                raise StorageError("Some excerpts were not stored; retry the same request")
            # Keep previous excerpts until ALL replacements have been stored successfully.
            result = await self._client.delete_by_query(
                index=self._index,
                refresh=True,
                query={
                    "bool": {
                        "filter": [{"term": {"document_id": first_excerpt.document_id}}],
                        "must_not": [{"ids": {"values": list(excerpt_records)}}],
                    }
                },
            )
            self._checked(result.body)
            return {
                "document_id": first_excerpt.document_id,
                "excerpt_ids": list(excerpt_records),
                "count": len(excerpt_records),
                "current_path": first_excerpt.current_path,
            }

    async def sync_path(self, document_id: str, current_path: str) -> dict:
        with self._operation():
            result = await self._client.update_by_query(
                index=self._index,
                refresh=True,
                query={"term": {"document_id": document_id}},
                script={
                    "lang": "painless",
                    "source": "ctx._source.current_path = params.path",
                    "params": {"path": current_path},
                },
            )
            body = self._checked(result.body)
            return {
                "document_id": document_id,
                "current_path": current_path,
                "updated": body.get("updated", 0),
                "matched": body.get("total", 0),
            }

    async def search(self, query: str, limit: int) -> dict:
        with self._operation():
            result = await self._client.search(
                index=self._index,
                size=limit,
                query={"multi_match": {"query": query, "fields": ["text^2", "summary"]}},
            )
            body = self._checked(result.body)
            hits = []
            for hit in body["hits"]["hits"]:
                entry = {"excerpt_id": hit["_id"], "score": hit["_score"], **hit["_source"]}
                if len(json.dumps([*hits, entry], ensure_ascii=False)) > 10000:
                    break
                hits.append(entry)
            return {"hits": hits, "truncated": len(hits) < len(body["hits"]["hits"])}
