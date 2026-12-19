import unittest
from unittest.mock import MagicMock

from langchain_core.documents import Document

from app import hybrid_retrieval


def make_doc(key, content):
    document_id, chunk_index = key
    return Document(
        page_content=content,
        metadata={
            "knowledge_base_id": 1,
            "document_id": document_id,
            "chunk_index": chunk_index,
            "source": f"doc{document_id}.txt",
        },
    )


class FakeStore:
    def __init__(self, docs, vector_hits, distances=None):
        self.docs = docs
        self.vector_hits = vector_hits
        self.distances = distances or [0.80] * len(vector_hits)
        self.similarity_calls = []

    def get(self, where=None, include=None):
        return {
            "ids": [
                f"{doc.metadata['document_id']}_{doc.metadata['chunk_index']}"
                for doc in self.docs
            ],
            "documents": [doc.page_content for doc in self.docs],
            "metadatas": [doc.metadata for doc in self.docs],
        }

    def similarity_search(self, query, k=4, filter=None):
        self.similarity_calls.append((query, k, filter))
        return self.vector_hits[:k]

    def similarity_search_with_score(self, query, k=4, filter=None):
        self.similarity_calls.append((query, k, filter))
        return [
            (doc, self.distances[index])
            for index, doc in enumerate(self.vector_hits[:k])
        ]


class HybridRetrievalTests(unittest.TestCase):
    def setUp(self):
        hybrid_retrieval._corpus_cache.clear()
        self.docs = [
            make_doc((1, 1), "苹果 香蕉 水果"),
            make_doc((1, 2), "胡萝卜 蔬菜"),
            make_doc((1, 3), "兔子 洞穴 动物"),
        ]
        self.store = FakeStore(
            self.docs,
            [self.docs[0], self.docs[1]],
        )

    def test_bm25_candidate_is_merged_with_vector_results(self):
        result = hybrid_retrieval.search_knowledge_base(
            self.store,
            "兔子",
            collection_name="kb_1_test",
            knowledge_base_id=1,
            top_k=3,
        )

        keys = {
            (document.metadata["document_id"], document.metadata["chunk_index"])
            for document in result
        }
        self.assertEqual(len(result), 3)
        self.assertIn((1, 3), keys)
        self.assertEqual(
            self.store.similarity_calls[0][1],
            hybrid_retrieval.DEFAULT_CANDIDATE_K,
        )

    def test_confident_vector_result_skips_bm25_fusion(self):
        store = FakeStore(
            self.docs,
            [self.docs[0], self.docs[1]],
            distances=[0.80, 0.90],
        )

        result = hybrid_retrieval.search_knowledge_base(
            store,
            "兔子",
            collection_name="kb_1_confident",
            knowledge_base_id=1,
            top_k=3,
        )

        keys = {
            (document.metadata["document_id"], document.metadata["chunk_index"])
            for document in result
        }
        self.assertNotIn((1, 3), keys)
        self.assertEqual(len(result), 2)

    def test_falls_back_to_vector_when_corpus_unavailable(self):
        store = MagicMock()
        store.get.return_value = MagicMock()
        store.similarity_search.return_value = [make_doc((1, 1), "x")]

        result = hybrid_retrieval.search_knowledge_base(
            store,
            "问题",
            collection_name="kb_1_other",
            knowledge_base_id=1,
            top_k=4,
        )

        self.assertEqual(len(result), 1)
        store.similarity_search.assert_called_once_with(
            "问题",
            k=4,
            filter={"knowledge_base_id": 1},
        )

    def test_bm25_scores_prefer_lexical_match(self):
        corpus = hybrid_retrieval._Corpus(
            [doc.page_content for doc in self.docs],
            [doc.metadata for doc in self.docs],
        )

        scores = corpus.bm25_scores("兔子")

        self.assertEqual(scores.index(max(scores)), 2)

    def test_tokenizer_handles_cjk_and_english(self):
        tokens = hybrid_retrieval.tokenize("OCR 是光学字符识别")

        self.assertIn("ocr", tokens)
        self.assertIn("光学", tokens)
        self.assertIn("识别", tokens)
