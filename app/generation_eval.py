import json
import re

METRIC_KEYS = ("faithfulness", "relevance", "key_points")


def parse_judge_json(text: str) -> dict:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Judge returned an empty response")

    cleaned = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.S)
    if fenced:
        cleaned = fenced.group(1).strip()

    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("Judge response is not valid JSON") from None
        try:
            data = json.loads(cleaned[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError("Judge response is not valid JSON") from exc

    if not isinstance(data, dict):
        raise ValueError("Judge response must be a JSON object")

    result = {}
    for key in METRIC_KEYS:
        value = data.get(key)
        if isinstance(value, bool):
            value = int(value)
        elif isinstance(value, float) and value in (0.0, 1.0):
            value = int(value)
        elif isinstance(value, str):
            value = {
                "0": 0, "1": 1, "false": 0, "true": 1,
                "no": 0, "yes": 1, "否": 0, "是": 1,
            }.get(value.strip().lower())
        if value not in (0, 1):
            raise ValueError(f"Judge field {key!r} must be 0 or 1")
        result[key] = value

    reason = data.get("reason", "")
    result["reason"] = reason.strip() if isinstance(reason, str) else str(reason)
    return result


def aggregate_judge_scores(records: list[dict]) -> dict:
    judged = [
        record for record in records
        if isinstance(record.get("judge"), dict)
    ]

    def mean(rows: list[dict], key: str):
        if not rows:
            return None
        return sum(row["judge"][key] for row in rows) / len(rows)

    metrics = {
        "total": len(records),
        "judged": len(judged),
        "judge_failures": len(records) - len(judged),
        "faithfulness": mean(judged, "faithfulness"),
        "relevance": mean(judged, "relevance"),
        "key_points": mean(judged, "key_points"),
    }

    for label, answerable in (("answerable", True), ("unanswerable", False)):
        subset = [
            record for record in judged
            if bool(record.get("answerable")) is answerable
        ]
        if not subset:
            continue
        metrics[label] = {
            "count": len(subset),
            "faithfulness": mean(subset, "faithfulness"),
            "relevance": mean(subset, "relevance"),
            "key_points": mean(subset, "key_points"),
        }
    return metrics
