import os
import tempfile
import unittest
from pathlib import Path
from typing import TypedDict
from unittest.mock import patch

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from app.knowledge_graph import create_checkpointer


class GraphState(TypedDict, total=False):
    question: str
    answer: str


class CheckpointPersistenceTests(unittest.TestCase):
    def test_sqlite_checkpointer_persists_across_connections(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "checkpoints.sqlite"
            first = create_checkpointer(path)
            builder = StateGraph(GraphState)
            builder.add_node("answer", lambda state: {"answer": "持久化回答"})
            builder.add_edge(START, "answer")
            builder.add_edge("answer", END)
            config = {"configurable": {"thread_id": "persist-test"}}

            builder.compile(checkpointer=first).invoke(
                {"question": "测试问题"},
                config=config,
            )
            first.conn.close()

            second = create_checkpointer(path)
            try:
                restored = builder.compile(checkpointer=second).get_state(config)
            finally:
                second.conn.close()

            self.assertEqual(restored.values["question"], "测试问题")
            self.assertEqual(restored.values["answer"], "持久化回答")

    def test_memory_backend_can_be_selected_for_tests(self):
        with patch.dict(os.environ, {"RAG_CHECKPOINT_BACKEND": "memory"}):
            self.assertIsInstance(create_checkpointer(), InMemorySaver)
