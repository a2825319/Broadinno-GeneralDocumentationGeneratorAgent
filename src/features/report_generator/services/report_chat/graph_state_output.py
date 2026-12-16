"""Serialize workflow node updates for inspection in generated DOCX files."""

import json
import math
from dataclasses import fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel


class GraphNodeStateOutput(BaseModel):
    node: str
    outputJson: str


_RUNTIME_FIELDS = {"model", "progress_callback", "graph_trace"}


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (Decimal, UUID)):
        return str(value)
    if isinstance(value, Enum):
        return _json_safe(value.value)
    if isinstance(value, BaseModel):
        return _json_safe(value.model_dump(mode="python"))
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: _json_safe(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, dict):
        return {
            str(key): (
                f"<runtime {type(item).__name__}>" if str(key) in _RUNTIME_FIELDS
                else _json_safe(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return {"type": "bytes", "length": len(value)}
    return f"<runtime {type(value).__name__}>"


def graph_node_output(node: str, update: Any) -> GraphNodeStateOutput:
    return GraphNodeStateOutput(
        node=node,
        outputJson=json.dumps(_json_safe(update), ensure_ascii=False, allow_nan=False),
    )


_DECISIONS: dict[str, dict[str, dict[str, tuple[str, Any]]]] = {
    "outline": {
        "classify_question": {
            "answer_question": ("intent_decision", "answer"),
            "assess_readiness": ("intent_decision", "assess"),
        },
        "assess_readiness": {
            "clarify": ("readiness_decision", False),
            "resolve_source_mode": ("readiness_decision", True),
        },
        "route_open_sample": {
            "clarify": ("source_decision", False),
            "classified": ("source_decision", True),
        },
    },
    "docx": {
        "prepare_docx": {
            "list_document_samples": ("content_source_decision", "list"),
            "read_document_sample": ("content_source_decision", "read"),
            "draft_from_outline": ("content_source_decision", "outline_llm"),
            "export_plan": ("content_source_decision", "export_plan"),
        },
        "list_document_samples": {
            "decide_sample_lookup": ("metadata_decision", True),
            "draft_from_outline": ("metadata_decision", False),
            "draft_from_user_data": ("metadata_decision", False),
        },
        "decide_sample_lookup": {
            "read_document_sample": ("lookup_decision", True),
            "draft_from_outline": ("lookup_decision", False),
            "draft_from_user_data": ("lookup_decision", False),
        },
        "read_document_sample": {
            "draft_from_json": ("sample_decision", True),
            "draft_from_outline": ("sample_decision", False),
            "draft_from_user_data": ("sample_decision", "user_data"),
        },
    },
}


def decision_outputs(nodes: list[str], kind: Literal["outline", "docx"]) -> list[GraphNodeStateOutput]:
    """Record the selected branch for the virtual diamonds in the React Flow graph."""
    routes = _DECISIONS[kind]
    top_level = [node for node in nodes if " / " not in node]
    outputs = []
    for source, target in zip(top_level, top_level[1:]):
        decision = routes.get(source, {}).get(target)
        if decision:
            decision_name, result = decision
            outputs.append(graph_node_output(decision_name, {
                "sourceNode": source, "result": result, "nextNode": target,
            }))
    return outputs
