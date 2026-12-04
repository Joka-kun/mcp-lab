# Official MCP SDK v2 qualification POC

This experiment validates the official MCP Python SDK 2.3.0 in three modes:

1. in-process Client-to-MCPServer;
2. stdio Client launching a server subprocess;
3. Streamable HTTP Client connecting to a loopback server.

It asserts modern protocol negotiation (2026-07-28), tool discovery, schema generation and tool calls.

This is not a production service and is not imported by the application. The dependency is pinned at the top level for this isolated experiment; a complete transitive lock is required before any production adoption. It does not test the live OpenAI tunnel, the active profile, or the existing 42-tool runtime.
