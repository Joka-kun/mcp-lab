from __future__ import annotations

import asyncio
import socket
import subprocess
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

from server import mcp


SERVER = Path(__file__).with_name("server.py")
EXPECTED_PROTOCOL = "2026-07-28"
EXPECTED_TOOLS = {"echo", "health"}


async def verify_contract(client: Client) -> None:
    assert client.protocol_version == EXPECTED_PROTOCOL, client.protocol_version

    result = await client.list_tools()
    names = {tool.name for tool in result.tools}
    assert names == EXPECTED_TOOLS, names

    echo_tool = next(tool for tool in result.tools if tool.name == "echo")
    assert echo_tool.input_schema["properties"]["message"]["type"] == "string"
    assert "message" in echo_tool.input_schema["required"]

    health = await client.call_tool("health", {})
    assert not health.is_error
    assert any(getattr(block, "text", None) == "ok" for block in health.content)

    echo = await client.call_tool("echo", {"message": "mcp-lab"})
    assert not echo.is_error
    assert any(getattr(block, "text", None) == "mcp-lab" for block in echo.content)


async def verify_in_process() -> None:
    async with Client(mcp, raise_exceptions=True) as client:
        await verify_contract(client)


async def verify_stdio() -> None:
    server = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER)],
    )
    async with Client(server) as client:
        await verify_contract(client)


def find_free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def verify_streamable_http() -> None:
    port = find_free_port()
    process = subprocess.Popen(
        [
            sys.executable,
            str(SERVER),
            "--transport",
            "streamable-http",
            "--port",
            str(port),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    last_error: Exception | None = None
    try:
        url = f"http://127.0.0.1:{port}/mcp"
        for _ in range(60):
            if process.poll() is not None:
                raise RuntimeError(
                    f"SDK HTTP server exited early with code {process.returncode}"
                )
            try:
                async with asyncio.timeout(3):
                    async with Client(url) as client:
                        await verify_contract(client)
                        return
            except AssertionError:
                raise
            except Exception as exc:
                last_error = exc
                await asyncio.sleep(0.1)
        raise AssertionError("SDK Streamable HTTP server did not become ready") from last_error
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                await asyncio.to_thread(process.wait, 5)
            except subprocess.TimeoutExpired:
                process.kill()
                await asyncio.to_thread(process.wait, 5)


async def main() -> None:
    await verify_in_process()
    print("PASS: official SDK in-process protocol and tool contract")

    await verify_stdio()
    print("PASS: official SDK stdio subprocess lifecycle and tool contract")

    await verify_streamable_http()
    print("PASS: official SDK Streamable HTTP transport and tool contract")


if __name__ == "__main__":
    asyncio.run(main())
