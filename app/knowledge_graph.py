import logging
from typing import TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from app import knowledge_chat as chat_service


logger = logging.getLogger(__name__)


class KnowledgeState(TypedDict, total=False):
    question: str
    knowledge_base_id: int
    user_id: int
    collection_name: str
    allowed_document_ids: list[int]
    request_id: str
    context: str
    sources: list[str]
    citations: list[dict]
    answer: str
    usage: dict | None


def retrieve(state: KnowledgeState) -> dict:
    return chat_service.retrieve_chunks(
        scope=state,
        question=state["question"],
        request_id=state["request_id"],
    )


def generate(state: KnowledgeState) -> dict:
    request_id = state["request_id"]

    if not state.get("context"):
        chat_service.log_token_usage(request_id, "standard", None, called=False)
        return {
            "answer": "知识库中没有找到相关信息。",
            "usage": None,
        }

    model_called = False
    try:
        model = chat_service.create_chat_model()
        model_called = True
        response = (chat_service.PROMPT | model).invoke({
            "context": state["context"],
            "question": state["question"],
        })
        usage = getattr(response, "usage_metadata", None)

        if not isinstance(response.content, str):
            raise RuntimeError("模型返回了非文本内容")
    except Exception:
        chat_service.log_token_usage(request_id, "standard", None, called=model_called)
        raise

    chat_service.log_token_usage(request_id, "standard", usage, called=True)
    return {
        "answer": response.content,
        "usage": usage,
    }


def build_knowledge_graph():
    builder = StateGraph(KnowledgeState)
    builder.add_node("retrieve", retrieve)
    builder.add_node("generate", generate)
    builder.add_edge(START, "retrieve")
    builder.add_edge("retrieve", "generate")
    builder.add_edge("generate", END)
    return builder.compile()


graph = build_knowledge_graph()


def run_knowledge_graph(state: dict) -> dict:
    return graph.invoke(state)


def generate_stream(state: KnowledgeState) -> dict:
    writer = get_stream_writer()
    request_id = state["request_id"]

    if not state.get("context"):
        answer = "知识库中没有找到相关信息。"
        chat_service.log_token_usage(request_id, "stream", None, called=False)
        writer({"type": "token", "content": answer})
        return {"answer": answer, "usage": None}

    model_stream = None
    usage = None
    model_called = False
    parts = []
    try:
        model = chat_service.create_chat_model()
        model_called = True
        model_stream = (chat_service.PROMPT | model).stream({
            "context": state["context"],
            "question": state["question"],
        })

        for chunk in model_stream:
            chunk_usage = getattr(chunk, "usage_metadata", None)
            if chunk_usage is not None:
                usage = chunk_usage
            content = chunk.content
            if not isinstance(content, str):
                raise RuntimeError("模型返回了非文本片段")
            if content:
                parts.append(content)
                writer({"type": "token", "content": content})

        answer = "".join(parts)
        if not answer.strip():
            raise RuntimeError("模型没有返回有效回答")
    except Exception:
        chat_service.log_token_usage(request_id, "stream", usage, called=model_called)
        raise
    else:
        chat_service.log_token_usage(request_id, "stream", usage, called=model_called)
        return {"answer": answer, "usage": usage}
    finally:
        if model_stream is not None:
            close = getattr(model_stream, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    logger.exception("关闭模型数据流失败")


def build_stream_graph():
    builder = StateGraph(KnowledgeState)
    builder.add_node("generate", generate_stream)
    builder.add_edge(START, "generate")
    builder.add_edge("generate", END)
    return builder.compile()


stream_graph = build_stream_graph()


def stream_knowledge_graph(state: dict):
    return stream_graph.stream(state, stream_mode=["custom", "updates"])
