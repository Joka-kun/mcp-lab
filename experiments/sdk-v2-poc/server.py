from __future__ import annotations

import argparse

from mcp.server import MCPServer


mcp = MCPServer("MCP Lab SDK v2 qualification")


@mcp.tool()
def health() -> str:
    """Return a static health marker."""
    return "ok"


@mcp.tool()
def echo(message: str) -> str:
    """Return the supplied message unchanged."""
    return message


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
    )
    parser.add_argument("--port", type=int, default=18765)
    args = parser.parse_args()

    if args.transport == "stdio":
        mcp.run()
    else:
        mcp.run(
            transport="streamable-http",
            host="127.0.0.1",
            port=args.port,
            streamable_http_path="/mcp",
        )


if __name__ == "__main__":
    main()
