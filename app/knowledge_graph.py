import logging
from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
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
    conversation_id: str
    history: list[dict]
    search_query: str
    context: str
    sources: list[str]
    citations: list[dict]
    answer: str
    usage: dict | None
    streaming: bool


def rewrite(state: KnowledgeState) -> dict:
    question = state["question"]
    history = state.get("history") or []
    history_text = "\n".join(
        f"{'用户' if item.get('role') == 'user' else '助手'}：{item.get('content', '')}"
        for item in history[-6:]
        if item.get("role") in {"user", "assistant"}
        and isinstance(item.get("content"), str)
    )

    if not history_text:
        return {"search_query": question}

    prompt = (
        "请把多轮对话中的最新问题改写成一句独立、完整的检索问题。\n"
        "要求：只输出改写后的问题，不要回答，不要解释；保留专有名词；"
        "如果最新问题本身已经完整，则原样输出。\n\n"
        f"对话历史：\n{history_text}\n\n"
        f"最新问题：{question}\n\n"
        "独立检索问题："
    )

    model_called = False
    usage = None
    try:
        model = chat_service.create_chat_model()
        model_called = True
        response = model.invoke(prompt)
        usage = getattr(response, "usage_metadata", None)
        content = getattr(response, "content", None)
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("查询改写返回为空")
        return {"search_query": content.strip()}
    except Exception:
        logger.exception("查询改写失败，使用原问题")
        return {"search_query": question}
    finally:
        chat_service.log_token_usage(
            state["request_id"], "rewrite", usage, called=model_called,
        )


def retrieve(state: KnowledgeState) -> dict:
    return chat_service.retrieve_chunks(
        scope=state,
        question=state.get("search_query") or state["question"],
        request_id=state["request_id"],
    )


def generate(state: KnowledgeState) -> dict:
    request_id = state["request_id"]
    question = state.get("search_query") or state["question"]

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
            "question": question,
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


def generate_stream(state: KnowledgeState) -> dict:
    writer = get_stream_writer()
    request_id = state["request_id"]
    question = state.get("search_query") or state["question"]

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
            "question": question,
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


def select_generate(state: KnowledgeState) -> str:
    return "generate_stream" if state.get("streaming") else "generate"


checkpointer = InMemorySaver()


def build_knowledge_graph():
    builder = StateGraph(KnowledgeState)
    builder.add_node("rewrite", rewrite)
    builder.add_node("retrieve", retrieve)
    builder.add_node("generate", generate)
    builder.add_node("generate_stream", generate_stream)
    builder.add_edge(START, "rewrite")
    builder.add_edge("rewrite", "retrieve")
    builder.add_conditional_edges(
        "retrieve",
        select_generate,
        {
            "generate": "generate",
            "generate_stream": "generate_stream",
        },
    )
    builder.add_edge("generate", END)
    builder.add_edge("generate_stream", END)
    return builder.compile(checkpointer=checkpointer)


graph = build_knowledge_graph()


def run_knowledge_graph(state: dict, config: dict | None = None) -> dict:
    return graph.invoke(state, config=config)


def stream_knowledge_graph(state: dict, config: dict | None = None):
    return graph.stream(
        state,
        config=config,
        stream_mode=["custom", "updates"],
    )
