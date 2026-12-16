"""Collect DOCX workflow steps even when generation stops with an error."""

from dataclasses import dataclass, field
from typing import Any, Callable

from .graph_state_output import GraphNodeStateOutput, graph_node_output


@dataclass
class DocxGraphTrace:
    nodes: list[str] = field(default_factory=list)
    state_outputs: list[GraphNodeStateOutput] = field(default_factory=list)
    active_node: str | None = None
    on_node: Callable[[str], None] | None = None

    def start(self, node: str) -> None:
        self.nodes.append(node)
        self.active_node = node
        if self.on_node:
            self.on_node(node)

    def finish(self, node: str) -> None:
        if self.active_node == node:
            self.active_node = None

    def nested(self, node: str) -> None:
        self.nodes.append(node)
        if self.on_node:
            self.on_node(node)

    def record(self, node: str, output: Any) -> None:
        self.state_outputs.append(graph_node_output(node, output))

    @property
    def failed_node(self) -> str:
        if self.active_node:
            return self.active_node
        return next((node for node in reversed(self.nodes) if " / " not in node), "load_thread")
