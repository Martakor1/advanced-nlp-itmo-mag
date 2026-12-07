"""Export the actual library graph without network calls or an LLM request."""

import argparse
import asyncio
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from langchain_openai import ChatOpenAI

from file_organizer.adapter.tool.elastic_backend.elastic_mcp import (
    ElasticsearchMCPAdapter,
)
from file_organizer.adapter.tool.elastic_tools import ElasticTools
from file_organizer.core.config import Settings
from file_organizer.core.file_organizer_agent import FileOrganizerAgent
from file_organizer.core.lang_graph_agent_conversation import LangGraphAgentConversation


async def export(output: Path):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="lab1-graph-") as temporary:
        settings = Settings(workspace_root=Path(temporary), elasticsearch_enabled=False)
        agent = FileOrganizerAgent(settings)
        await agent.initialize(with_conversation=False)
        # Construct the production wrappers; never discover or call the transport.
        transport = ElasticsearchMCPAdapter(
            {"transport": "streamable_http", "url": "http://127.0.0.1:8000/mcp"}
        )
        elastic = ElasticTools(transport, agent.file_system_backend, agent.excerpt_backend)
        tools = [*agent.local_tools, *elastic.tools]
        conversation = LangGraphAgentConversation(
            ChatOpenAI(model="gpt-4.1-mini", api_key="unused-offline-graph-export"),
            tools,
            skills=agent.skill_toolkit.catalog,
        )
        graph = conversation.graph.get_graph()
        (output / "langgraph.mmd").write_text(graph.draw_mermaid() + "\n", encoding="utf-8")
        (output / "langgraph.json").write_text(
            json.dumps(graph.to_json(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (output / "tool_catalog.json").write_text(
            json.dumps(
                [
                    {
                        "name": item.name,
                        "description": item.description,
                        "input_schema": item.args_schema.model_json_schema(),
                    }
                    for item in tools
                ],
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        lines = ["digraph Agent {", "rankdir=LR;", 'node [shape=box,fontname="Arial"];']
        for identifier in graph.nodes:
            label = {
                "__start__": "START",
                "__end__": "END",
                "model": "model / LLM",
                "tools": "tools / ToolNode",
            }.get(identifier, identifier)
            lines.append(f"{json.dumps(identifier)} [label={json.dumps(label)}];")
        for edge in graph.edges:
            attributes = ' [style=dashed,label="conditional"]' if edge.conditional else ""
            lines.append(f"{json.dumps(edge.source)} -> {json.dumps(edge.target)}{attributes};")
        lines.append("}")
        dot_path = output / "langgraph.dot"
        dot_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if shutil.which("dot"):
            subprocess.run(
                ["dot", "-Tsvg", str(dot_path), "-o", str(output / "langgraph.svg")], check=True
            )
        await agent.close()
    print(f"Exported actual model/tools graph and {len(tools)} tool schemas to {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path(__file__).resolve().parents[1] / "graphs"
    )
    asyncio.run(export(parser.parse_args().output))
