import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from langchain_core.documents import Document
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

from app import knowledge_chat as api
from app import rag, retrieval_cache
from app.models import (
    Base,
    KnowledgeBase,
    KnowledgeChatRecord,
    KnowledgeDocument,
    User,
)


class KnowledgeChatTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RAG_REDIS_URL": ""}))
        engine = create_engine("sqlite+pysqlite:///:memory:")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)

        self.db = Session(engine)
        self.addCleanup(self.db.close)

        self.user_a = User(username="test_a", hashed_password="unused")
        self.user_b = User(username="test_b", hashed_password="unused")
        self.db.add_all([self.user_a, self.user_b])
        self.db.flush()

        library = KnowledgeBase(
            name="A的知识库",
            user_id=self.user_a.id,
        )
        self.db.add(library)
        self.db.flush()

        self.library_id = library.id
        self.collection_name = f"kb_{library.id}_{'a' * 32}"
        library.index_collection = self.collection_name

        document = KnowledgeDocument(
            original_name="test.txt",
            storage_name=f"{'b' * 32}.txt",
            size=5,
            knowledge_base_id=library.id,
        )
        self.db.add(document)
        self.db.flush()
        self.document_id = document.id
        self.db.commit()

        # 替换实际向量库、嵌入模型和聊天模型。
        self.chroma = self.mock_attribute("Chroma")
        self.embeddings = self.mock_attribute("_embeddings")
        self.model = self.mock_attribute("ChatOpenAI")
        self.prompt = self.mock_attribute("PROMPT")

        self.store = self.chroma.return_value
        self.chain = self.prompt.__or__.return_value
        self.chain.invoke.return_value = SimpleNamespace(
            content="这是测试回答",
        )

        self.store.similarity_search.return_value = [
            Document(
                page_content="只属于A的测试资料",
                metadata={
                    "knowledge_base_id": self.library_id,
                    "document_id": self.document_id,
                    "source": "test.txt",
                    "page": 1,
                    "chunk_index": 1,
                },
            )
        ]

    def mock_attribute(self, name):
        patcher = patch.object(api, name)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def ask(self, owner, *, question="资料说了什么？", conversation_id=None):
        return api.chat_with_knowledge_base(
            knowledge_base_id=self.library_id,
            payload=api.KnowledgeQuestion(
                question=question,
                conversation_id=conversation_id,
            ),
            db=self.db,
            current_user=owner,
        )

    def assert_no_external_calls(self):
        self.chroma.assert_not_called()
        self.embeddings.assert_not_called()
        self.model.assert_not_called()

    def test_owner_uses_only_assigned_collection(self):
        result = self.ask(self.user_a)

        self.assertEqual(result["answer"], "这是测试回答")
        self.assertEqual(
            result["knowledge_base_id"],
            self.library_id,
        )
        self.assertEqual(result["sources"], ["test.txt"])
        self.assertEqual(
            result["citations"][0]["document_id"],
            self.document_id,
        )

        arguments = self.chroma.call_args.kwargs
        self.assertEqual(
            arguments["collection_name"],
            self.collection_name,
        )
        self.assertFalse(
            arguments["create_collection_if_not_exists"]
        )

        self.store.similarity_search.assert_called_once_with(
            "资料说了什么？",
            k=4,
            filter={"knowledge_base_id": self.library_id},
        )
        self.assertEqual(self.model.call_count, 2)
        self.chain.invoke.assert_called_once()

    def test_other_user_is_rejected_before_retrieval(self):
        with self.assertRaises(HTTPException) as caught:
            self.ask(self.user_b)

        self.assertEqual(caught.exception.status_code, 404)
        self.assert_no_external_calls()

    def test_invalidated_index_does_not_call_model(self):
        self.db.execute(
            update(KnowledgeBase)
            .where(KnowledgeBase.id == self.library_id)
            .values(index_collection=None)
        )
        self.db.commit()

        with self.assertRaises(HTTPException) as caught:
            self.ask(self.user_a)

        self.assertEqual(caught.exception.status_code, 409)
        self.assert_no_external_calls()

    def test_shared_collection_is_not_allowed(self):
        self.db.execute(
            update(KnowledgeBase)
            .where(KnowledgeBase.id == self.library_id)
            .values(index_collection="intern_rag")
        )
        self.db.commit()

        with self.assertRaises(HTTPException) as caught:
            self.ask(self.user_a)

        self.assertEqual(caught.exception.status_code, 500)
        self.assert_no_external_calls()

    def test_invalid_chunk_ownership_does_not_call_model(self):
        cases = [
            {
                "knowledge_base_id": self.library_id + 100,
                "document_id": self.document_id,
            },
            {
                "knowledge_base_id": self.library_id,
                "document_id": self.document_id + 100,
            },
        ]

        for metadata in cases:
            with self.subTest(metadata=metadata):
                self.store.similarity_search.return_value = [
                    Document(
                        page_content="不应发送给模型的资料",
                        metadata=metadata,
                    )
                ]

                with self.assertRaises(HTTPException) as caught:
                    self.ask(self.user_a)

                self.assertEqual(caught.exception.status_code, 409)
                self.model.assert_not_called()
                self.chain.invoke.assert_not_called()

    def test_empty_search_does_not_call_model(self):
        self.store.similarity_search.return_value = []

        result = self.ask(self.user_a)

        self.assertEqual(
            result["answer"],
            "知识库中没有找到相关信息。",
        )
        self.assertEqual(result["sources"], [])
        self.assertEqual(result["citations"], [])
        self.model.assert_not_called()
        self.chain.invoke.assert_not_called()

    def test_index_change_during_generation_rejects_answer(self):
        def generate_and_invalidate(_inputs):
            self.db.execute(
                update(KnowledgeBase)
                .where(KnowledgeBase.id == self.library_id)
                .values(index_collection=None)
            )
            self.db.commit()
            return SimpleNamespace(content="不应返回的旧索引回答")

        self.chain.invoke.side_effect = generate_and_invalidate

        with self.assertRaises(HTTPException) as caught:
            self.ask(self.user_a)

        self.assertEqual(caught.exception.status_code, 409)
        self.chain.invoke.assert_called_once()

    def test_success_saves_history(self):
        result = self.ask(self.user_a)

        records = self.db.scalars(
            select(KnowledgeChatRecord).where(
                KnowledgeChatRecord.knowledge_base_id == self.library_id,
            )
        ).all()

        self.assertEqual(len(records), 1)

        record = records[0]
        self.assertEqual(record.question, "资料说了什么？")
        self.assertEqual(record.answer, result["answer"])
        self.assertEqual(record.sources, result["sources"])
        self.assertEqual(record.citations, result["citations"])
        self.assertIsNotNone(record.created_at)

    def test_followup_uses_conversation_history(self):
        self.model.return_value.invoke.side_effect = [
            SimpleNamespace(content="YES"),
            SimpleNamespace(content="改写后的问题"),
            SimpleNamespace(content="YES"),
        ]

        first = self.ask(self.user_a)
        conversation_id = first["conversation_id"]

        self.assertIsInstance(conversation_id, str)
        self.assertEqual(self.model.return_value.invoke.call_count, 1)

        second = self.ask(
            self.user_a,
            question="那它的条件呢？",
            conversation_id=conversation_id,
        )

        self.assertEqual(second["conversation_id"], conversation_id)
        self.assertEqual(self.model.return_value.invoke.call_count, 3)

        calls = self.model.return_value.invoke.call_args_list
        self.assertIn("判断下面资料是否足以回答用户问题", calls[0].args[0])
        self.assertIn("资料说了什么？", calls[0].args[0])

        rewrite_prompt = calls[1].args[0]
        self.assertIn("资料说了什么？", rewrite_prompt)
        self.assertIn("这是测试回答", rewrite_prompt)
        self.assertIn("那它的条件呢？", rewrite_prompt)

        self.assertEqual(
            self.store.similarity_search.call_args.args[0],
            "改写后的问题",
        )
        self.assertEqual(
            self.chain.invoke.call_args.args[0]["question"],
            "改写后的问题",
        )

    def test_grade_retries_with_rewritten_query(self):
        self.model.return_value.invoke.side_effect = [
            SimpleNamespace(content="NO"),
            SimpleNamespace(content="新的检索问题"),
            SimpleNamespace(content="YES"),
        ]

        result = self.ask(self.user_a)

        self.assertEqual(result["answer"], "这是测试回答")
        calls = self.store.similarity_search.call_args_list
        self.assertEqual(calls[0].args[0], "资料说了什么？")
        self.assertEqual(calls[1].args[0], "新的检索问题")
        self.assertEqual(self.model.return_value.invoke.call_count, 3)
        self.assertEqual(
            self.chain.invoke.call_args.args[0]["question"],
            "新的检索问题",
        )

    def test_logs_retrieval_and_reported_usage_with_the_same_request_id(self):
        self.chain.invoke.return_value.usage_metadata = {
            "input_tokens": 40, "output_tokens": 10, "total_tokens": 50,
        }

        with (
            patch.object(api, "write_metric") as retrieval,
            patch("app.rag_metrics.write_metric") as usage,
        ):
            self.ask(self.user_a)

        event, request_id = retrieval.call_args.args
        self.assertEqual(event, "retrieval")
        self.assertGreaterEqual(retrieval.call_args.kwargs["elapsed_ms"], 0)
        self.assertEqual(retrieval.call_args.kwargs["matched_chunks"], 1)
        standard_calls = [
            usage_call for usage_call in usage.call_args_list
            if usage_call.kwargs.get("mode") == "standard"
        ]
        self.assertEqual(len(standard_calls), 1)
        self.assertEqual(
            standard_calls[0].args,
            ("token_usage", request_id),
        )
        self.assertEqual(
            standard_calls[0].kwargs,
            {
                "mode": "standard",
                "status": "reported",
                "input_tokens": 40,
                "output_tokens": 10,
                "total_tokens": 50,
            },
        )

    def test_reuses_verified_chunks_only_for_the_current_index(self):
        cached_values = {}

        def store_cached_value(key, value, *, ex):
            self.assertEqual(ex, 300)
            cached_values[key] = value

        fake_redis = SimpleNamespace(get=cached_values.get, set=store_cached_value)
        with (
            patch.dict("os.environ", {"RAG_REDIS_URL": "redis://redis:6379/0"}),
            patch.object(retrieval_cache, "_redis_client", return_value=fake_redis),
            patch.object(api, "write_metric") as metric,
        ):
            first = self.ask(self.user_a)
            self.assertEqual(metric.call_args.kwargs["cache_status"], "miss")
            self.assertEqual(self.ask(self.user_a)["citations"], first["citations"])
            self.assertEqual(metric.call_args.kwargs["cache_status"], "hit")
            self.chroma.assert_called_once()
            self.embeddings.assert_called_once()
            self.assertEqual(self.chain.invoke.call_count, 2)

            self.db.execute(
                update(KnowledgeBase)
                .where(KnowledgeBase.id == self.library_id)
                .values(index_collection=f"kb_{self.library_id}_{'c' * 32}")
            )
            self.db.commit()
            self.ask(self.user_a)
            self.assertEqual(metric.call_args.kwargs["cache_status"], "miss")
            self.assertEqual(self.chroma.call_count, 2)

    def test_failed_retrieval_is_logged_as_error(self):
        self.store.similarity_search.side_effect = RuntimeError("search failed")
        with (
            patch.object(api, "write_metric") as metric,
            self.assertLogs(api.logger, level="ERROR"),
        ):
            with self.assertRaises(HTTPException) as caught:
                self.ask(self.user_a)

        self.assertEqual(caught.exception.status_code, 500)
        self.assertEqual(metric.call_args.kwargs["status"], "error")
        self.model.assert_not_called()

    def test_redis_unavailable_uses_chroma(self):
        with (
            patch.dict("os.environ", {"RAG_REDIS_URL": "redis://redis:6379/0"}),
            patch.object(retrieval_cache, "_redis_client") as client,
            patch.object(api, "write_metric") as metric,
        ):
            client.return_value.get.side_effect = RedisConnectionError("offline")
            self.assertEqual(self.ask(self.user_a)["answer"], "这是测试回答")

        self.chroma.assert_called_once()
        client.return_value.set.assert_not_called()
        self.assertEqual(metric.call_args.kwargs["cache_status"], "unavailable")


class EmbeddingReuseTests(unittest.TestCase):
    def test_concurrent_calls_share_one_model(self):
        rag._load_embeddings.cache_clear()
        self.addCleanup(rag._load_embeddings.cache_clear)

        with patch.object(rag, "HuggingFaceEmbeddings") as build_model:
            with ThreadPoolExecutor(max_workers=8) as pool:
                models = list(pool.map(lambda _: rag._embeddings(), range(16)))

        build_model.assert_called_once()
        self.assertTrue(all(model is build_model.return_value for model in models))
