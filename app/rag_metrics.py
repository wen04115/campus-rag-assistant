import json
import logging
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path


LOG_PATH = Path(__file__).resolve().parents[1] / "data" / "rag_metrics.log"

metrics_logger = logging.getLogger("campus_rag.metrics")
metrics_logger.setLevel(logging.INFO)
metrics_logger.propagate = False

try:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    metrics_logger.addHandler(RotatingFileHandler(
        LOG_PATH, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8", delay=True,
    ))
except OSError:
    logging.getLogger(__name__).exception("无法初始化 RAG 指标日志目录")


def write_metric(event: str, request_id: str, **fields) -> None:
    metrics_logger.info(json.dumps({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": event,
        "request_id": request_id,
        **fields,
    }))


def log_token_usage(request_id: str, mode: str, usage: dict | None, *, called: bool) -> None:
    if not called:
        status = "not_called"
        input_tokens = output_tokens = total_tokens = 0
    elif not isinstance(usage, dict) or not usage:
        status = "unavailable"
        input_tokens = output_tokens = total_tokens = None
    else:
        status = "reported"
        input_tokens = usage.get("input_tokens")
        output_tokens = usage.get("output_tokens")
        total_tokens = usage.get("total_tokens")

    write_metric(
        "token_usage", request_id, mode=mode, status=status,
        input_tokens=input_tokens, output_tokens=output_tokens, total_tokens=total_tokens,
    )
