import logging
import math
import re
import threading
from collections import Counter

from langchain_core.documents import Document


logger = logging.getLogger(__name__)

BM25_K1 = 1.5
BM25_B = 0.75
RRF_K = 60
DEFAULT_CANDIDATE_K = 20
# 向量 top1/top2 距离相对差小于该值时，认为向量排序不够确定，再用 BM25 融合。
CONFIDENCE_GAP_RATIO = 0.05

_ALNUM = re.compile(r"[a-z0-9_]+")
_CJK = re.compile(r"[\u4e00-\u9fff]+")


class HybridRetrievalUnavailable(RuntimeError):
    pass


def tokenize(text: str) -> list[str]:
    """英文按单词、中文按相邻双字切分，避免额外引入分词依赖。"""
    text = (text or "").lower()
    tokens = _ALNUM.findall(text)
    for run in _CJK.findall(text):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


def _chunk_key(metadata: dict):
    document_id = metadata.get("document_id")
    chunk_index = metadata.get("chunk_index")
    if isinstance(document_id, int) and isinstance(chunk_index, int):
        return (document_id, chunk_index)
    return None


class _Corpus:
    def __init__(self, documents: list[str], metadatas: list[dict]):
        self.documents = documents
        self.metadatas = metadatas
        self.keys = []
        self.term_freqs = []
        self.df = Counter()
        self.lengths = []

        for content, metadata in zip(documents, metadatas):
            key = _chunk_key(metadata)
            if key is None:
                raise HybridRetrievalUnavailable("chunk metadata incomplete")
            self.keys.append(key)
            tokens = tokenize(content)
            counts = Counter(tokens)
            self.term_freqs.append(counts)
            self.lengths.append(len(tokens))
            self.df.update(counts.keys())

        self.avgdl = (
            sum(self.lengths) / len(self.lengths)
            if self.lengths
            else 0.0
        )
        self.by_key = {
            key: index for index, key in enumerate(self.keys)
        }

    def bm25_scores(self, query: str) -> list[float]:
        query_terms = tokenize(query)
        count = len(self.documents)
        scores = [0.0] * count
        if not query_terms or not count:
            return scores

        for index, frequencies in enumerate(self.term_freqs):
            doc_len = self.lengths[index]
            denominator_base = BM25_K1 * (
                1 - BM25_B + BM25_B * doc_len / (self.avgdl or 1.0)
            )
            total = 0.0
            for term in query_terms:
                tf = frequencies.get(term)
                if not tf:
                    continue
                df = self.df[term]
                idf = math.log(1 + (count - df + 0.5) / (df + 0.5))
                total += (
                    idf * tf * (BM25_K1 + 1)
                    / (tf + denominator_base)
                )
            scores[index] = total
        return scores

    def top_indices(self, query: str, limit: int) -> list[int]:
        scores = self.bm25_scores(query)
        order = sorted(
            range(len(scores)),
            key=lambda index: scores[index],
            reverse=True,
        )
        return [
            index for index in order[:limit]
            if scores[index] > 0
        ]


_corpus_cache: dict[str, _Corpus] = {}
_cache_lock = threading.Lock()


def _load_corpus(store, collection_name: str, knowledge_base_id: int) -> _Corpus:
    with _cache_lock:
        cached = _corpus_cache.get(collection_name)
        if cached is not None:
            return cached

    try:
        data = store.get(
            where={"knowledge_base_id": knowledge_base_id},
            include=["documents", "metadatas"],
        )
    except Exception as exc:
        raise HybridRetrievalUnavailable("load corpus failed") from exc

    if not isinstance(data, dict):
        raise HybridRetrievalUnavailable("unexpected corpus")
    documents = data.get("documents")
    metadatas = data.get("metadatas")
    if (
        not isinstance(documents, list)
        or not isinstance(metadatas, list)
        or not documents
        or len(documents) != len(metadatas)
    ):
        raise HybridRetrievalUnavailable("empty corpus")

    corpus = _Corpus(
        documents,
        [metadata or {} for metadata in metadatas],
    )
    with _cache_lock:
        _corpus_cache[collection_name] = corpus
    return corpus


def _vector_search(store, query: str, knowledge_base_id: int, k: int):
    return store.similarity_search(
        query,
        k=k,
        filter={"knowledge_base_id": knowledge_base_id},
    )


def _vector_is_confident(results) -> bool:
    if len(results) < 2:
        return False
    first = results[0][1]
    second = results[1][1]
    if not isinstance(first, (int, float)) or not isinstance(second, (int, float)):
        return False
    if first <= 0:
        return False
    return (second - first) / first >= CONFIDENCE_GAP_RATIO


def search_knowledge_base(
    store,
    query: str,
    *,
    collection_name: str,
    knowledge_base_id: int,
    top_k: int = 4,
    candidate_k: int = DEFAULT_CANDIDATE_K,
) -> list[Document]:
    """BM25+向量混合召回后用 RRF 重排；向量结果明显分出胜负时直接采用。"""
    try:
        corpus = _load_corpus(store, collection_name, knowledge_base_id)
        vector_results = store.similarity_search_with_score(
            query,
            k=candidate_k,
            filter={"knowledge_base_id": knowledge_base_id},
        )
        if not isinstance(vector_results, list):
            raise HybridRetrievalUnavailable("unexpected vector result")
        vector_docs = []
        for item in vector_results:
            if not isinstance(item, (tuple, list)) or len(item) != 2:
                raise HybridRetrievalUnavailable("unexpected vector item")
            vector_docs.append(item[0])
    except HybridRetrievalUnavailable:
        return _vector_search(store, query, knowledge_base_id, top_k)
    except Exception:
        logger.exception("混合检索失败，回退到向量检索")
        return _vector_search(store, query, knowledge_base_id, top_k)

    if _vector_is_confident(vector_results):
        return vector_docs[:top_k]

    vector_keys = []
    for document in vector_docs:
        key = _chunk_key(document.metadata)
        if key is not None and key in corpus.by_key:
            vector_keys.append(key)

    bm25_keys = [
        corpus.keys[index]
        for index in corpus.top_indices(query, candidate_k)
    ]

    rrf_scores: dict[tuple[int, int], float] = {}
    for rank, key in enumerate(vector_keys, 1):
        rrf_scores[key] = rrf_scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
    for rank, key in enumerate(bm25_keys, 1):
        rrf_scores[key] = rrf_scores.get(key, 0.0) + 1.0 / (RRF_K + rank)

    if not rrf_scores:
        return _vector_search(store, query, knowledge_base_id, top_k)

    ordered = sorted(
        rrf_scores.items(),
        key=lambda item: (-item[1], item[0]),
    )
    matched = []
    for key, _ in ordered[:top_k]:
        index = corpus.by_key[key]
        matched.append(Document(
            page_content=corpus.documents[index],
            metadata=corpus.metadatas[index],
        ))
    return matched
