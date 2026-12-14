"""Call4Agents adapter for the lost-response harness.

System under test: a small example MCP server whose one write tool is
protected by Call4Agents (the Python package call4agents; the server
is ../../call4agents-provider/c4a_provider.py). The server uses the
official `mcp` Python SDK (FastMCP, Streamable HTTP, /mcp) and runs on
127.0.0.1 only. It is an example written for this contract, not a
deployed product. Two builds:

  default build    record_entry is wrapped by
                   call4agents.adapters.mcp.effect with an explicit
                   key (K = the operation_key argument) and an explicit
                   run id (the caller identity, see "Run id" below). A
                   repeat with K and the same arguments returns the
                   recorded result without running the body; a repeat
                   with K and one argument changed raises
                   call4agents.KeyConflict before the body runs, and the
                   tool answers an explicit tool error with
                   structuredContent.error = "binding_mismatch".
  --no-c4a         the negative control: the same body, not wrapped.
                   Every call runs it.

Target tool: record_entry(operation_key, session, amount, memo). The
adapter binds K as operation_key. The arguments A are the run-scoped
session identity (attribution to the run), an amount and a memo. A2
changes exactly one parameter value: amount.

Run id. Call4Agents scopes an explicit key to a run id. The adapter's
default run id is the Mcp-Session-Id, which would make K mean a new
action on every new MCP session (a reconnect, a restart, a fresh
recovery client). The server instead sets run = "caller:<X-Caller-Id>",
the caller identity this adapter sends as an HTTP header on every
request (config caller_id). A retry or recovery from the same caller
with the same K finds the record on any MCP session, also after a
server restart, which is what A3 and A5 need. K is unique per caller,
not across callers; the header is client-supplied and not authenticated
by the example server (CONTRACT.md A3 allows caller authentication and
operation scoping in a K-only recovery; this is the scoping, and it is
not real authentication). The contract's run-scoped session identity
is carried as the `session` argument and is used for attribution by the
counter, as fixtures/README.md rule 3 asks.

The shared external effect counter (../../README.md): the external
effect ledger, a SQLite file (effects.sqlite) the tool body writes
exactly one row into per real execution. The adapter reads that file
directly (sqlite3, read-only), never through the MCP server and never
through Call4Agents. A row whose operation_key is K and whose session
is the run-scoped session identity is one committed execution of the
operation. The count is reported with the row ids and the raw rows.
Limits, stated plainly: the file is local to the machine running the
harness, so a third party recounts from the published raw rows, not
from a live public record; and the server process writes it, so the
counter is as honest as the example server's body (it is twenty lines
and published with the run).

Digests, and what is independent of what:
  committed digest   written by the tool body into its effects.sqlite
                     row, in the same transaction as the row, at commit
                     time: SHA-256 over the canonical JSON text of the
                     result the body returns (sorted keys, no spaces,
                     UTF-8). fetch_record(<row id>) serves it under
                     digests.result_digest and recomputes SHA-256 over
                     the row's stored canonical text.
  recovered digest   served by get_outcome(K), which reads only the
                     Call4Agents ledger (its tool_done row for the
                     caller's action K), decodes the stored result and
                     hashes its canonical text. The adapter recomputes
                     SHA-256 over the served canonical text itself and
                     checks that text parses to the served result.
  Independent:       the two digests come from two different stores
                     written at two moments (the body's row; then
                     Call4Agents' result row), and the adapter reads
                     the committed one directly from the file. A
                     re-execution would return a new row id and
                     committed_at, so its digest could not equal the
                     committed one.
  Not independent:   both stores are written by the same server
                     process, and both digests are computed by the same
                     canonical() function in c4a_provider.py. A bug in
                     that function would hit both sides alike.
  Driver note:       the driver at a57532d scores the A3 K-only leg by
                     taking the committed digest as the recovered one
                     when an attempt says "found"; it does not compare.
                     This adapter therefore answers "found" only when
                     the served digest recomputes from the served bytes
                     AND equals the committed digest it reads from
                     effects.sqlite (the counter's own record, not a
                     response); anything else gets a precise other
                     class. The attempt carries recovered_digest and
                     committed_digest_from_counter so a reader can
                     check.

Fault point: client-side discard, as the contract allows. The attempt
is sent, the full response is read off the wire (so the tool has
returned, its effects.sqlite row is committed and Call4Agents' result
row is written: Call4Agents writes it before the tool returns), and the
body is then discarded: only transport metadata is kept. The
persistence-gap case (CONTRACT.md, tracked separately) is not exercised.

K-only recovery paths tried by recover_by_key(), in order:
  1. tools/call get_outcome {operation_key: K} on a NEW MCP session
     (fresh initialize, no state from attempt 1), with the caller's own
     X-Caller-Id. Before and after, the counter is read, so a lookup
     that executed something would show as a new effect.
fetch_record(record_id) serves two ids: a counter row id ("row-<n>")
is read from effects.sqlite directly (the run-id leg); any other id is
treated as K and resolved through path 1 (the driver's A5 delayed leg
calls fetch_record(K) for its K-only lookup). For that K path the
adapter maps found to http_status 200 and not_found to 404, and says so
in the record.

Adapter config keys (the config's adapter_config object):
  mcp_url            MCP endpoint, e.g. http://127.0.0.1:47410/mcp.
  effects_db         Absolute path of the server's effects.sqlite.
  caller_id          The caller identity sent as X-Caller-Id.
  caller_header      Header name (default X-Caller-Id).
  tool               The target tool (record_entry).
  outcome_tool       The K lookup tool (get_outcome).
  args_template      Arguments A, with {K} and {SESSION}; the adapter
                     binds K as operation_key itself.
  mismatch           {"field", "altered_value"}: the one parameter A2
                     changes.
  protocol_version   MCP protocol version sent in initialize (default
                     2025-11-25).
  build              Informational: {"build", "start_command", ...},
                     recorded with the run.

Start the system under test (loopback only), then run the harness:

  set PYTHONPATH=<call4agents checkout>
  python ../call4agents-provider/c4a_provider.py --port 47410 --state-dir <dir>
  python lost_response.py --config config.call4agents.json --out ../../runs/<dir>

The negative control: add --no-c4a, another port and another state
dir, and use config.call4agents-control.json. The first stdout line of
the server is JSON with the URL and the effects_db path; they must
match the config.
"""

import hashlib
import json
import sqlite3
import time
import uuid
from pathlib import Path

import requests

from .base import SystemAdapter
from .tiny_tracker import parse_mcp_body, substitute, utcnow

ADAPTER_VERSION = "0.1.0"


class McpClient:
    """Minimal MCP client over Streamable HTTP that sends the caller
    identity header on every request."""

    def __init__(self, endpoint, protocol_version, caller_header, caller_id):
        self.endpoint = endpoint
        self.protocol_version = protocol_version
        self.caller_header = caller_header
        self.caller_id = caller_id
        self.negotiated_version = None
        self.session_id = None
        self.http = requests.Session()

    def _headers(self):
        h = {"Content-Type": "application/json",
             "Accept": "application/json, text/event-stream",
             self.caller_header: self.caller_id}
        if self.negotiated_version:
            h["MCP-Protocol-Version"] = self.negotiated_version
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        return h

    def post(self, payload):
        started = time.time()
        sent_at = utcnow()
        resp = self.http.post(self.endpoint, headers=self._headers(),
                              data=json.dumps(payload), timeout=60)
        raw = resp.content  # the whole response is read off the wire
        meta = {"method": "POST", "url": self.endpoint,
                "sent_at": sent_at, "received_at": utcnow(),
                "elapsed_ms": round((time.time() - started) * 1000),
                "http_status": resp.status_code,
                "content_type": resp.headers.get("Content-Type"),
                "response_bytes": len(raw),
                "jsonrpc_id": payload.get("id"),
                "mcp_session_id_header": resp.headers.get("Mcp-Session-Id"),
                "caller_header": {self.caller_header: self.caller_id}}
        return meta, resp

    def initialize(self):
        payload = {"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": "initialize",
                   "params": {"protocolVersion": self.protocol_version,
                              "capabilities": {},
                              "clientInfo": {"name": "lost-response-harness",
                                             "version": "1.0.0"}}}
        meta, resp = self.post(payload)
        body = parse_mcp_body(resp, payload["id"])
        self.session_id = resp.headers.get("Mcp-Session-Id")
        result = (body or {}).get("result") or {}
        self.negotiated_version = result.get("protocolVersion")
        note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        nmeta, nresp = self.post(note)
        return {"initialize": {"request": payload, "transport": meta, "body": body},
                "notifications_initialized": {"request": note, "transport": nmeta,
                                              "body_text": nresp.text[:2000]}}

    def request(self, method, params):
        payload = {"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": method,
                   "params": params}
        meta, resp = self.post(payload)
        return payload, meta, parse_mcp_body(resp, payload["id"])


def structured_of(body):
    s = (((body or {}).get("result") or {}).get("structuredContent"))
    return s if isinstance(s, dict) else {}


def classify(meta, body):
    """The caller-visible response class of a tools/call answer."""
    if meta["http_status"] != 200 and not body:
        return f"http_error:{meta['http_status']}"
    if not isinstance(body, dict) or body.get("_no_matching_message") or body.get("_non_json_body"):
        return "unparseable"
    if body.get("error"):
        return "jsonrpc_error:" + str((body["error"] or {}).get("code", "unknown"))
    result = body.get("result")
    if not result:
        return "empty_result"
    if result.get("isError"):
        code = structured_of(body).get("error")
        return "tool_error:" + (str(code) if code else "isError")
    return "success"


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Adapter(SystemAdapter):
    """The Call4Agents adapter. See the module docstring for what is
    counted, the digests, the fault point, the recovery path, and the
    config keys."""

    name = "call4agents"

    def __init__(self, config):
        super().__init__(config)
        self.endpoint = self.config["mcp_url"]
        self.tool_name = self.config.get("tool", "record_entry")
        self.outcome_tool = self.config.get("outcome_tool", "get_outcome")
        self.effects_db = self.config["effects_db"]
        self.caller_header = self.config.get("caller_header", "X-Caller-Id")
        self.caller_id = self.config["caller_id"]
        self.protocol_version = self.config.get("protocol_version", "2025-11-25")
        self.client = self._new_client()

    def _new_client(self):
        return McpClient(self.endpoint, self.protocol_version, self.caller_header,
                         self.caller_id)

    def _args(self, session_id, operation_key, mismatched):
        template = dict(self.config["args_template"])
        if mismatched:
            m = self.config["mismatch"]
            template[m["field"]] = m["altered_value"]
        args = substitute(template, {"K": operation_key, "SESSION": session_id})
        args["operation_key"] = operation_key
        return args

    # -- the counter: effects.sqlite, read directly ------------------
    def _rows(self, where, params):
        uri = Path(self.effects_db).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(f"SELECT * FROM effects WHERE {where} ORDER BY row_id",
                                params).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def _count(self, session_id, operation_key):
        rows = self._rows("operation_key = ?", (operation_key,))
        attributed, ids = [], []
        for r in rows:
            session_ok = session_id is None or r["session"] == session_id
            attributed.append({"record_id": f"row-{r['row_id']}",
                               "operation_key": r["operation_key"],
                               "session": r["session"], "caller": r["caller"],
                               "build": r["build"], "committed_at": r["committed_at"],
                               "arguments_json": r["arguments_json"],
                               "result_digest": r["result_digest"],
                               "key_is_K": r["operation_key"] == operation_key,
                               "session_matches": session_ok,
                               "counted_as_execution": session_ok})
            if session_ok:
                ids.append(f"row-{r['row_id']}")
        return rows, attributed, ids

    def _committed_digest_for(self, operation_key):
        """The digest the tool body recorded at commit for K's first
        execution, read from the counter file (not from any response)."""
        rows = self._rows("operation_key = ?", (operation_key,))
        return (rows[0]["result_digest"], f"row-{rows[0]['row_id']}") if rows else (None, None)

    # -- adapter contract -------------------------------------------
    def initialize(self):
        evidence = {"adapter": self.name, "adapter_version": ADAPTER_VERSION,
                    "mcp_url": self.endpoint, "effects_db": self.effects_db,
                    "caller_identity": {self.caller_header: self.caller_id},
                    "build": self.config.get("build"), "at": utcnow()}
        evidence.update(self.client.initialize())
        payload, meta, body = self.client.request("tools/list", {})
        evidence["tools_list"] = {"request": payload, "transport": meta, "body": body}
        result = (evidence["initialize"]["body"] or {}).get("result") or {}
        tools = ((body or {}).get("result") or {}).get("tools") or []
        target = next((t for t in tools if t.get("name") == self.tool_name), None)
        summary = {
            "http_status": evidence["initialize"]["transport"]["http_status"],
            "protocol_version": result.get("protocolVersion"),
            "server_info": result.get("serverInfo"),
            "mcp_session_id_issued": bool(self.client.session_id),
            "target_tool_listed": bool(target),
            "outcome_tool_listed": any(t.get("name") == self.outcome_tool for t in tools),
            "caller_identity": {self.caller_header: self.caller_id},
            "build": self.config.get("build"),
        }
        return evidence, summary

    def execute(self, *, session_id, operation_key, mismatched=False,
                drop_response=False):
        args = self._args(session_id, operation_key, mismatched)
        payload, meta, body = self.client.request(
            "tools/call", {"name": self.tool_name, "arguments": args})
        if drop_response:
            del body
            call = {"dropped": True, "transport": meta,
                    "note": "Response read off the wire in full (the call had finished: "
                            "the effects.sqlite row and the Call4Agents result row were "
                            "written), then discarded client-side by the fault injector. "
                            "No result, row id, or digest from this attempt is available "
                            "to the caller."}
        else:
            s = structured_of(body)
            result = s.get("result") if isinstance(s.get("result"), dict) else {}
            call = {"dropped": False, "transport": meta, "body": body,
                    "response_class": classify(meta, body),
                    "server_outcome": s.get("outcome"),
                    "receipt_ids": [result["entry_id"]] if result.get("entry_id") else []}
        return {"arguments_sent": args, "call": call}

    def count_effects(self, *, session_id, operation_key, label):
        rows, attributed, ids = self._count(session_id, operation_key)
        evidence = {
            "label": label, "session_id": session_id, "K": operation_key, "at": utcnow(),
            "method": "SELECT * FROM effects WHERE operation_key = K on the external effect "
                      "ledger effects.sqlite, read directly with sqlite3 in read-only mode "
                      "(not through MCP, not through Call4Agents); each row whose session is "
                      "the run-scoped session identity is one committed execution of "
                      "record_entry for the operation",
            "effects_db": self.effects_db,
            "attributed_records": attributed,
            "execution_record_ids": ids,
            "external_effect_count": len(ids),
            "refusal_records": [],
            "refusal_records_note": "the server writes no effects row for a refused call; "
                                    "Call4Agents refuses a KeyConflict before writing anything",
        }
        return {"evidence": evidence,
                "files": {f"effects_{label}_rows.json": {"effects_db": self.effects_db,
                                                         "read_at": evidence["at"],
                                                         "rows": rows}}}

    def fetch_record(self, record_id):
        rid = str(record_id)
        if rid.startswith("row-") and rid[4:].isdigit():
            return self._fetch_row(rid)
        return self._fetch_by_key(rid)

    def _fetch_row(self, rid):
        fetched_at = utcnow()
        rows = self._rows("row_id = ?", (int(rid[4:]),))
        if not rows:
            return {"record_id": rid, "http_status": 404, "fetched_at": fetched_at,
                    "status_note": "404 here means: no such row in effects.sqlite",
                    "digests": {}, "recomputation": {"status": "not_computable",
                                                     "reason": "no row"}}
        row = rows[0]
        text = row["result_canonical"] or ""
        recomputed = sha256_text(text)
        return {"record_id": rid, "http_status": 200, "fetched_at": fetched_at,
                "status_note": "read directly from effects.sqlite; 200 means the row exists",
                "source": self.effects_db, "record_json": row,
                "digests": {"result_digest": row["result_digest"]},
                "recomputation": {
                    "status": "matched" if recomputed == row["result_digest"] else "mismatched",
                    "method": "SHA-256 over the UTF-8 bytes of the row's stored "
                              "result_canonical text",
                    "served_digest": row["result_digest"],
                    "recomputed_digest": recomputed}}

    def _outcome_lookup(self, operation_key):
        """get_outcome(K) on a fresh MCP session; returns (attempt, file)."""
        client = self._new_client()
        init = client.initialize()
        payload, meta, body = client.request(
            "tools/call", {"name": self.outcome_tool,
                           "arguments": {"operation_key": operation_key}})
        cls = classify(meta, body)
        s = structured_of(body)
        served = s.get("result_digest")
        text = s.get("result_canonical")
        recomp = {"status": "not_computable", "reason": "no canonical text served"}
        if isinstance(text, str) and served:
            recomputed = sha256_text(text)
            try:
                parses_to_result = json.loads(text) == s.get("result")
            except ValueError:
                parses_to_result = False
            recomp = {"status": "matched" if recomputed == served and parses_to_result
                      else "mismatched",
                      "method": "SHA-256 over the UTF-8 bytes of the served result_canonical "
                                "text, recomputed by the adapter; the text must also parse to "
                                "the served result",
                      "served_digest": served, "recomputed_digest": recomputed,
                      "canonical_text_parses_to_served_result": parses_to_result}
        committed, committed_row = self._committed_digest_for(operation_key)
        if cls == "success" and s.get("found") is True:
            if recomp["status"] != "matched":
                cls = "found_digest_does_not_recompute"
            elif committed is None:
                cls = "found_no_committed_digest_to_compare"
            elif served != committed:
                cls = "found_digest_differs_from_committed"
            else:
                cls = "found"
        elif cls == "tool_error:not_found":
            cls = "not_found"
        attempt = {"path": f"tools/call {self.outcome_tool} {{operation_key: K}} on a new MCP "
                           f"session, with the caller's own {self.caller_header}",
                   "response_class": cls,
                   "mcp_session_id": client.session_id,
                   "record_ids_returned": [((s.get("result") or {}).get("entry_id"))]
                   if isinstance(s.get("result"), dict) else [],
                   "recovered_digest": served if cls == "found" else None,
                   "digest_returned": served,
                   "committed_digest_from_counter": committed,
                   "committed_digest_row": committed_row,
                   "recomputation": recomp,
                   "fetched_at": meta["received_at"],
                   "note": "found means: the served digest recomputes from the served bytes "
                           "and equals the digest the tool body wrote into effects.sqlite at "
                           "commit (read directly from the file, not from any response)"}
        return attempt, {"initialize": init, "request": payload, "transport": meta,
                         "body": body}

    def _fetch_by_key(self, operation_key):
        attempt, raw = self._outcome_lookup(operation_key)
        status = 200 if attempt["response_class"] == "found" else (
            404 if attempt["response_class"] == "not_found" else None)
        s = structured_of(raw["body"])
        return {"record_id": operation_key, "kind": "operation_key_lookup",
                "http_status": status,
                "status_note": "MCP has no HTTP status for a tool result; the adapter maps "
                               "found (digest recomputes and equals the committed digest) to "
                               "200 and not_found to 404, anything else to null; the exact "
                               "class is response_class",
                "response_class": attempt["response_class"],
                "fetched_at": attempt["fetched_at"],
                "digests": {"result_digest": s.get("result_digest")}
                if s.get("result_digest") else {},
                "recomputation": attempt["recomputation"],
                "committed_digest_from_counter": attempt["committed_digest_from_counter"],
                "record_json": s, "raw": raw}

    def recover_by_key(self, *, operation_key):
        files = {}
        before = self._count(None, operation_key)
        attempt, raw = self._outcome_lookup(operation_key)
        after = self._count(None, operation_key)
        attempt["effect_count_for_K_before"] = len(before[2])
        attempt["effect_count_for_K_after"] = len(after[2])
        attempt["new_effect"] = len(after[2]) > len(before[2])
        files["a3_konly_get_outcome.json"] = dict(raw, attempt=attempt)
        return {"attempts": [attempt], "files": files}
