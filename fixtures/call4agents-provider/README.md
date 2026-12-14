# Call4Agents example provider

A small MCP server (official `mcp` Python SDK, FastMCP, Streamable HTTP at
`/mcp`, 127.0.0.1 only) whose one write tool is protected by Call4Agents. It
is the system under test for `../harness/adapters/call4agents.py`. It is an
example written for this contract, not a deployed product.

- `record_entry(operation_key, session, amount, memo)`: the write. Each real
  execution appends exactly one row to `effects.sqlite` (the external effect
  ledger the harness counts). The row also holds the result, its canonical
  JSON text and its SHA-256 digest, written in the same transaction.
- `get_outcome(operation_key)`: the read by K. It reads only the Call4Agents
  record (never `effects.sqlite`) and returns the stored result, its
  canonical text and its SHA-256.

The run id that Call4Agents scopes a key to is `caller:<X-Caller-Id>`, the
caller identity header. It is not the MCP session id, so a retry or a
recovery from the same caller with the same K finds the record on a new MCP
session and after a restart. The header is not authenticated here.

`--no-c4a` builds the negative control: the same body without the
Call4Agents decorator.

## Run

Python 3.10 or later, `mcp` 1.x (tested with 1.30.0), and Call4Agents on the
path:

```
set PYTHONPATH=<call4agents checkout>
python c4a_provider.py --port 47410 --state-dir <dir>
python c4a_provider.py --port 47411 --state-dir <other dir> --no-c4a
```

The first stdout line is JSON with the URL, the `effects.sqlite` path, the
Call4Agents ledger path and the versions.
