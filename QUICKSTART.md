# MCP Lab Rust preview

Use a fresh Linux checkout with Git, local Docker Engine and Docker Compose v2.
The build downloads the pinned toolchain and native archives inside Docker.
The host needs no Python, uv, Node.js or Rust installation.

```sh
git clone "$MCP_LAB_REPOSITORY_URL" mcp-lab
cd mcp-lab
./mcp-lab install
docker compose ps
docker compose exec -T mcp mcp-lab server run --live-read-only
```

The last command starts an MCP stdio connection. Use it as the client command.
The observer exposes only `lab_status`, `workspace_list` and `project_list`.
The two lists require an existing compatible registry. A fresh deployment can
report status but does not yet provision a writable project registry.

Use `docker compose down` to stop the preview and `docker compose up -d --no-build`
to restart it. Keep the generated `.env` and external state directory together.
See [installation details](INSTALL.md) before choosing a host.
