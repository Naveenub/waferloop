"""MCP server entrypoint for the knowledge plane (requires the `mcp` extra).

Default deny: the server starts only with a pinned caller identity (`WL_MCP_AGENT`) and authorizes
each call against `mcp_knowledge.policy`. A request naming any other agent is refused. The index is
built at startup from the markdown files in `WL_KNOWLEDGE_DIR` (SOPs, recipes, FMEA write-ups); the
server refuses to start with no directory or no documents, so it cannot answer from an empty index.
"""

import os
from pathlib import Path

from fab_analytics.copilots import SopIndex, chunk_markdown

from mcp_knowledge.policy import pinned_agent, pinned_authorizer
from mcp_knowledge.tools import TOOL_SCHEMAS, KnowledgeServices, dispatch  # noqa: F401

DIR_ENV = "WL_KNOWLEDGE_DIR"


def load_index(directory: str | None) -> SopIndex:
    if not directory:
        raise RuntimeError(f"{DIR_ENV} is not set; refusing to start with an empty index")
    chunks = [
        c
        for p in sorted(Path(directory).glob("*.md"))
        for c in chunk_markdown(p.name, p.read_text())
    ]
    if not chunks:
        raise RuntimeError(f"no markdown documents with headings in {directory}")
    return SopIndex(chunks)


def main() -> None:
    from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]

    agent = pinned_agent()  # raises before the server opens if identity is missing or unknown
    authorize = pinned_authorizer(agent)
    svc = KnowledgeServices(index=load_index(os.environ.get(DIR_ENV)))
    app = FastMCP("waferloop-knowledge")

    @app.tool()
    def run_tool(agent: str, tool: str, args: dict) -> dict:
        return dispatch(svc, agent, tool, args, authorize=authorize)

    app.run()


if __name__ == "__main__":
    main()
