# Local CapCut dependencies

The `setup_capcut.ps1` script creates these directories:

- `tools/capcut-mcp-server/` — upstream TypeScript MCP server
- `tools/VectCutAPI/` — required Python HTTP backend

They are intentionally ignored by Git. Do not commit, edit, or delete these
checkouts manually unless you understand the upstream projects. Run setup
again to reuse an existing checkout; the script does not pull or overwrite an
existing repository.
