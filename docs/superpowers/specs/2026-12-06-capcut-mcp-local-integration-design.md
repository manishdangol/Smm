# CapCut MCP Local Integration Design

## Intent

Set up the CapCut MCP server locally and make it usable from this social-media
manager project without copying or modifying upstream source. The integration
should provide a repeatable Windows setup path and make the two required local
services discoverable by an MCP client.

## Goals

- Clone the upstream `Atx-Guy/capcut-mcp-server` into
  `tools/capcut-mcp-server`.
- Clone its required `VectCutAPI` backend into `tools/VectCutAPI`.
- Install/build the MCP server and install the backend's Python dependencies.
- Keep both external checkouts ignored by this repository.
- Add a generated/local MCP configuration that points to the built MCP entrypoint
  and uses `CAPCUT_API_URL=http://localhost:9001`.
- Add a health-check command/script that verifies the checkout, build output,
  backend dependency, and reachable API endpoint without creating or modifying a
  CapCut draft.
- Document startup, configuration, and troubleshooting for Windows.

## Non-goals

- Modifying upstream CapCut MCP or VectCutAPI source.
- Automating CapCut desktop login or account actions.
- Creating a new Python wrapper around all 11 MCP tools.
- Starting long-running services automatically as part of normal Facebook jobs.
- Committing `node_modules`, Python environments, generated builds, or external
  repositories.

## Constraints

- The host is Windows and the existing project uses PowerShell setup commands.
- The project currently has no root Node workspace or MCP configuration.
- CapCut MCP requires Node/npm; VectCutAPI requires Python and its own
  dependencies.
- Existing untracked user files must not be overwritten or removed.
- The default Facebook automation safety behavior remains unchanged.

## Approaches

### Sibling/local dependency — selected

Keep upstream repositories in ignored `tools/` directories and let this
repository own only orchestration, configuration, and documentation. This
preserves upstream history and makes updates straightforward.

### Vendored source

Copy upstream source into this repository and manage it as a workspace. This
would provide tighter pinning but duplicates code and complicates upstream
updates, so it is not selected.

## Design

### Directory and ignore policy

`tools/capcut-mcp-server/` and `tools/VectCutAPI/` are local checkouts and are
ignored. A checked-in `tools/README.md` explains that they are created by the
setup script and must not be committed.

The setup sources are:

- `https://github.com/Atx-Guy/capcut-mcp-server.git`
- `https://github.com/sun-guannan/VectCutAPI.git`

Both use their default repository branches rather than an invented commit pin.

### Setup

Add `scripts/setup_capcut.ps1` with safe, repeatable behavior:

1. Verify `git`, `node`, `npm`, and Python are available.
2. Clone each missing repository; refuse to overwrite a non-repository path.
3. Run `npm install` and `npm run build` in the MCP checkout.
4. Create/use a dedicated VectCutAPI virtual environment and install its
   requirements.
5. Ensure the project OpenCode configuration points at the built MCP server.
6. Print the exact commands needed to start VectCutAPI and connect an MCP
   client.

The script will not start services, alter `.env`, or run CapCut actions.

### Runtime configuration

Add a checked-in project `opencode.json` using OpenCode V2's
`mcp.servers.capcut` local-server schema. It launches
`node tools/capcut-mcp-server/dist/index.js` over stdio, uses the repository
as its working directory, and passes `CAPCUT_API_URL` to the server. The
checked-in config uses the local default `http://localhost:9001`; operators
can override it through the process environment when starting OpenCode.
Because the upstream server uses an older SDK, the config explicitly selects
the legacy MCP protocol.

Add `scripts/start_vectcutapi.ps1` to activate the dedicated environment and
launch `capcut_server.py` on the configured port. Add
`scripts/check_capcut.ps1` to check:

- MCP build output exists.
- VectCutAPI entrypoint and virtual environment exist.
- The configured API URL responds.
- The MCP configuration points to an existing server entrypoint.

The check must not invoke any editing tool or create a draft.

### Documentation

Update the root README with a CapCut integration section linking to the
scripts, prerequisites, startup order, MCP client configuration, and the
separation between the existing Facebook jobs and the optional CapCut service.

## Builder decisions left open

- Use the repository's existing Python launcher when available, otherwise
  `py -3.12`.
- Prefer `npm ci` when an upstream lockfile exists; otherwise use `npm install`.
- Use `CAPCUT_API_URL` from the process environment, defaulting to
  `http://localhost:9001`.
- Treat service startup as an explicit operator action rather than background
  automation.
