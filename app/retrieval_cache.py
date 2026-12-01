import json
import os
from functools import lru_cache
from hashlib import sha256
from typing import Literal

from langchain_core.documents import Document
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry


TTL_SECONDS = 300
CacheStatus = Literal["disabled", "miss", "hit", "unavailable"]


def retrieval_key(user_id: int, knowledge_base_id: int, collection: str, question: str) -> str:
    digest = sha256(question.encode("utf-8")).hexdigest()
    return f"campus-rag:retrieval:v1:{user_id}:{knowledge_base_id}:{collection}:{digest}"


@lru_cache(maxsize=1)
def _redis_client(url: str) -> Redis:
    return Redis.from_url(
        url,
        socket_connect_timeout=0.2,
        socket_timeout=0.2,
        retry=Retry(NoBackoff(), 0),
    )


def read_chunks(key: str) -> tuple[list[Document] | None, CacheStatus]:
    url = os.getenv("RAG_REDIS_URL")
    if not url:
        return None, "disabled"

    try:
        value = _redis_client(url).get(key)
    except (RedisError, ValueError):
        return None, "unavailable"

    if value is None:
        return None, "miss"

    try:
        items = json.loads(value)
        if not isinstance(items, list):
            return None, "miss"
        return [Document(**item) for item in items], "hit"
    except (ValueError, TypeError):
        return None, "miss"


def write_chunks(key: str, chunks: list[Document]) -> None:
    url = os.getenv("RAG_REDIS_URL")
    if not url:
        return

    try:
        payload = json.dumps([
            {"page_content": chunk.page_content, "metadata": chunk.metadata}
            for chunk in chunks
        ], ensure_ascii=False)
        _redis_client(url).set(key, payload, ex=TTL_SECONDS)
    except (RedisError, TypeError, ValueError):
        # Cache writes are optional. Chroma already supplied the result.
        return
