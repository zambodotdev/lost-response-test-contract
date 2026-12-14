"""A small MCP server whose one write tool is protected by Call4Agents.

The system under test for fixtures/harness/adapters/call4agents.py. It is
an example, not a product: one write tool, one read tool, one countable
backend, all local (127.0.0.1).

Tools (official `mcp` Python SDK, FastMCP, streamable HTTP at /mcp):

  record_entry(operation_key, session, amount, memo)
      The write. Its body appends exactly one row to a separate SQLite
      file, the external effect ledger (effects.sqlite), per real
      execution. The row carries the arguments, the result the body
      returns, the result's canonical JSON text and its SHA-256 digest,
      all written in the same transaction as the row. That digest is the
      committed result digest, recorded at commit time by the tool body
      and stored outside Call4Agents.

      In the default build the body is wrapped by
      call4agents.adapters.mcp.effect with an explicit key
      (key = operation_key) and an explicit run id (run = the caller
      identity from the X-Caller-Id header, see below). A repeat with the
      same key and the same arguments returns the recorded result and
      does not run the body. A repeat with the same key and one argument
      changed raises call4agents.KeyConflict before the body runs; the
      tool turns it into an explicit tool error with
      structuredContent.error = "binding_mismatch".

      With --no-c4a (the negative control) the body is NOT wrapped: every
      call runs it and writes a new row.

  get_outcome(operation_key)
      The read by K. It looks up the Call4Agents record of the caller's
      action named K (Ledger.latest("tool_done", <effect key>)), decodes
      the stored result, and returns it with its canonical JSON text and
      the SHA-256 of that text. It never reads effects.sqlite, so the
      digest it serves comes from the Call4Agents record, and the digest
      in effects.sqlite comes from the tool body: two stores, written at
      two moments (the body's transaction, then Call4Agents' tool_done
      row). Both digests are computed by the same canonical() function in
      this file, so they are not independent of this server's code.

Run id (Call4Agents' scope for a key): "caller:<X-Caller-Id>". The run id is
the caller identity, not the MCP session id (the adapter's default), so a
retry from the same caller with the same K finds the record also on a new
MCP session, after a reconnect or a server restart. A call without the
header is refused (missing_caller_identity). Two callers with the same K are
two different actions: K is unique per caller, not across callers. The
header is client-supplied and is not authenticated here.

Start (loopback only):

  python c4a_provider.py --port 47410 --state-dir <dir>            # Call4Agents build
  python c4a_provider.py --port 47411 --state-dir <dir> --no-c4a   # negative control

The first stdout line is JSON with the URL and the file paths.
"""

import argparse
import contextvars
import hashlib
import json
import sqlite3
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import CallToolResult, TextContent

TOOL_NAME = "contract.record_entry"     # the Call4Agents action name (name=)
CALLER_HEADER = "x-caller-id"

_executed = contextvars.ContextVar("executed", default=None)
_db_lock = threading.Lock()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def utcnow():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class EffectLedger:
    """The external effect ledger: one row per real execution of the body."""

    def __init__(self, path):
        self.path = str(path)
        with sqlite3.connect(self.path) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS effects (
                row_id INTEGER PRIMARY KEY AUTOINCREMENT,
                operation_key TEXT NOT NULL,
                session TEXT NOT NULL,
                caller TEXT,
                build TEXT NOT NULL,
                arguments_json TEXT NOT NULL,
                result_canonical TEXT,
                result_digest TEXT,
                committed_at TEXT NOT NULL)""")

    def append(self, *, operation_key, session, caller, build, arguments):
        with _db_lock, sqlite3.connect(self.path) as conn:
            committed_at = utcnow()
            cur = conn.execute(
                "INSERT INTO effects (operation_key, session, caller, build, arguments_json, "
                "committed_at) VALUES (?, ?, ?, ?, ?, ?)",
                (operation_key, session, caller, build, canonical(arguments), committed_at))
            row_id = cur.lastrowid
            result = {"entry_id": f"row-{row_id}", "operation_key": operation_key,
                      "session": session, "amount": arguments["amount"],
                      "memo": arguments["memo"], "committed_at": committed_at}
            text = canonical(result)
            conn.execute("UPDATE effects SET result_canonical = ?, result_digest = ? "
                         "WHERE row_id = ?", (text, sha256_hex(text), row_id))
        return result


def caller_of(ctx):
    try:
        request = ctx.request_context.request
        value = request.headers.get(CALLER_HEADER) if request is not None else None
    except Exception:  # noqa: BLE001 - no HTTP request: no caller identity
        return None
    return value or None


def tool_error(code, detail, **extra):
    payload = {"error": code, "detail": detail, **extra}
    return CallToolResult(content=[TextContent(type="text", text=canonical(payload))],
                          structuredContent=payload, isError=True)


def tool_ok(payload):
    return CallToolResult(content=[TextContent(type="text", text=canonical(payload))],
                          structuredContent=payload, isError=False)


def build_server(port, state_dir, use_c4a):
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    effects = EffectLedger(state_dir / "effects.sqlite")
    build = "call4agents" if use_c4a else "no-c4a-control"
    c4a = lg_mod = codec = None
    c4a_ledger_path = None
    if use_c4a:
        import call4agents as c4a
        from call4agents import codec
        from call4agents import ledger as lg_mod
        from call4agents.adapters import mcp as c4a_mcp
        c4a_ledger_path = state_dir / "c4a" / "ledger.sqlite"
        c4a_ledger_path.parent.mkdir(parents=True, exist_ok=True)
        c4a.init(str(c4a_ledger_path))

    def body(operation_key: str, session: str, amount: int, memo: str, ctx: Context) -> dict:
        marks = _executed.get()
        if marks is not None:
            marks.append(1)
        return effects.append(operation_key=operation_key, session=session,
                              caller=caller_of(ctx), build=build,
                              arguments={"operation_key": operation_key, "session": session,
                                         "amount": amount, "memo": memo})

    if use_c4a:
        def run_of(ctx):
            caller = caller_of(ctx)
            return f"caller:{caller}" if caller else None
        protected = c4a_mcp.effect(body, name=TOOL_NAME, run=run_of,
                                   key=lambda **a: a["operation_key"])
    else:
        protected = body

    mcp = FastMCP("c4a-contract-provider", host="127.0.0.1", port=port,
                  instructions="Example server for the lost-response test contract. "
                               "Send X-Caller-Id on every request.")

    @mcp.tool(name="record_entry",
              description="Append one ledger entry. operation_key names the action: the same "
                          "key with the same arguments returns the recorded result; the same "
                          "key with other arguments is refused (binding_mismatch).")
    def record_entry(operation_key: str, session: str, amount: int, memo: str,
                     ctx: Context) -> CallToolResult:
        if use_c4a and not caller_of(ctx):
            return tool_error("missing_caller_identity",
                              f"send the {CALLER_HEADER} header; it scopes operation keys")
        marks = []
        token = _executed.set(marks)
        try:
            result = protected(operation_key=operation_key, session=session,
                               amount=amount, memo=memo, ctx=ctx)
        except Exception as exc:  # noqa: BLE001 - every refusal is surfaced by name
            if c4a is not None and isinstance(exc, c4a.KeyConflict):
                return tool_error("binding_mismatch",
                                  "this operation_key already names a call with other "
                                  "arguments; nothing ran", operation_key=operation_key,
                                  recorded_arguments=exc.recorded, sent_arguments=exc.call_args,
                                  call4agents=str(exc))
            if c4a is not None and isinstance(exc, c4a.EffectInDoubt):
                return tool_error("in_doubt", str(exc), operation_key=operation_key)
            return tool_error("tool_failed:" + type(exc).__name__, str(exc),
                              operation_key=operation_key)
        finally:
            _executed.reset(token)
        text = canonical(result)
        return tool_ok({"outcome": "executed" if marks else "replayed", "result": result,
                        "result_digest": sha256_hex(text), "build": build})

    @mcp.tool(name="get_outcome",
              description="Recover the recorded outcome of this caller's operation_key "
                          "(result, canonical text, SHA-256 digest). Read-only.")
    def get_outcome(operation_key: str, ctx: Context) -> CallToolResult:
        if not use_c4a:
            return tool_error("not_found", "this build keeps no record by operation_key "
                                           "(no Call4Agents)", operation_key=operation_key,
                              found=False)
        caller = caller_of(ctx)
        if not caller:
            return tool_error("missing_caller_identity",
                              f"send the {CALLER_HEADER} header; it scopes operation keys")
        run_id = f"caller:{caller}"
        key = lg_mod.effect_key(run_id, TOOL_NAME, {"__c4a_key__": operation_key})
        ledger = c4a.current_ledger()
        done = ledger.latest("tool_done", key)
        if done is None:
            intent = ledger.latest("tool_intent", lg_mod.intent_key(key, 1))
            if intent is not None:
                return tool_error("in_progress_or_in_doubt",
                                  "an attempt was admitted but has no recorded result",
                                  operation_key=operation_key, found=False)
            return tool_error("not_found", "no recorded action for this caller and key",
                              operation_key=operation_key, found=False)
        result = codec.decode(done["payload"]["result"])
        text = canonical(result)
        return tool_ok({"found": True, "operation_key": operation_key, "result": result,
                        "result_canonical": text, "result_digest": sha256_hex(text),
                        "digest_alg": "sha-256 over UTF-8 canonical JSON (sorted keys, no spaces)",
                        "recorded_at_unix": done["t"], "c4a_seq": done["seq"],
                        "c4a_run_id": done["run_id"], "source": "Call4Agents ledger tool_done row"})

    info = {"mcp_url": f"http://127.0.0.1:{port}/mcp", "build": build,
            "effects_db": str((state_dir / "effects.sqlite").resolve()),
            "c4a_ledger": str(c4a_ledger_path.resolve()) if c4a_ledger_path else None,
            "c4a_tool_name": getattr(protected, "c4a_name", None),
            "python": sys.version.split()[0]}
    return mcp, info


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=47410)
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--no-c4a", action="store_true", help="negative control: no Call4Agents")
    a = ap.parse_args()
    mcp, info = build_server(a.port, a.state_dir, not a.no_c4a)
    import importlib.metadata as md
    info["mcp_version"] = md.version("mcp")
    if info["build"] == "call4agents":
        import call4agents
        info["call4agents_file"] = call4agents.__file__
    print(json.dumps(info), flush=True)
    mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
