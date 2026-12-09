"""mcp-retry-safe adapter for the lost-response harness.

System under test: mcp-retry-safe (github.com/ogdevhq/mcp-retry-safe;
not yet published to npm), retry safety
for tools on the official MCP TypeScript SDK v2. The library wraps a
tool handler: it claims the caller's idempotency key atomically in a
store, runs the handler once, stores the result with its digest, and
answers a later call with the same key from the store. The server
used here is the library's own contract server (contract/server.ts in
the mcp-retry-safe repository): an MCP server over Streamable HTTP
(stateless, a fresh server per request) whose one mutating tool,
charge_card, is wrapped by the library and backed by Postgres (PGlite
on a data directory, so the store and the ledger survive a full stop
and start of the process).

Operation identity K: the MCP request's _meta["idempotency-key"],
the library's documented key field. It is not a tool argument, so
arguments_sent records it under "_meta", next to the tool arguments.

Target tool: charge_card {customer, amount, _session_id}. Every
execution inserts exactly one ledger row carrying K and the session.
A2 changes exactly one parameter value: amount (configurable under
"mismatch").

The shared external effect counter (../../README.md): the ledger,
read over plain HTTP, never through MCP:
GET <public_base>/ledger?operation_key=K lists every row written for
K; each row whose session_id is the run-scoped session is one
committed execution. The count is reported with the ledger ids it was
counted from and the raw listing as served. Limits, stated plainly:
the server is local to the machine running the harness (127.0.0.1),
so a third party recounts from the published raw listing, not from a
live public record.

Digests: the library commits a result digest when the call
completes: SHA-256 (hex) of the RFC 8785 canonical JSON of the tool
result as the handler returned it (before the library adds its
_meta). fetch_record() and recover_by_key() report that value under
"result_digest" and recompute it from the served result bytes. The
recomputation here serializes with sorted keys, no whitespace and
UTF-8, which is RFC 8785 for the value types this tool returns
(strings, integers, objects, arrays); the record says so.

Fault point: client-side discard, as the contract allows. The attempt
is sent, the full HTTP response is read (the server answers only
after the call has completed, so the ledger row and the completion
record are committed), and the body is then discarded: only transport
metadata is kept.

K-only recovery paths tried by recover_by_key(), in order:
  1. tools/call get_operation_status {key: K}: the library's read-only
     status tool, through MCP, on a fresh connection. It returns the
     original result and its committed digest without running the
     tool.
  2. GET <public_base>/records/K: the contract server's REST lookup by
     operation key, outside MCP.

adapter_config keys:
  mcp_url           Streamable HTTP endpoint, e.g. http://127.0.0.1:4810/mcp
  public_base       base URL of the ledger and records, e.g. http://127.0.0.1:4810
  tool              "charge_card"
  key_field         _meta field carrying K (default "idempotency-key")
  status_tool       "get_operation_status"
  protocol_version  MCP protocol version sent (default "2025-11-25")
  args_template     tool arguments; "{SESSION}" is replaced by the session id
  mismatch          {"field": ..., "altered_value": ...} for A2
  build             free-form description of the build under test
"""

import hashlib
import json
import time
import uuid
from datetime import datetime, timezone

import requests

from .base import SystemAdapter


def _now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


class Adapter(SystemAdapter):
    name = "mcp_retry_safe"

    def __init__(self, config):
        super().__init__(config)
        self.endpoint = self.config["mcp_url"]
        self.public_base = self.config["public_base"].rstrip("/")
        self.tool_name = self.config.get("tool", "charge_card")
        self.key_field = self.config.get("key_field", "idempotency-key")
        self.status_tool = self.config.get("status_tool", "get_operation_status")
        self.protocol_version = self.config.get("protocol_version", "2025-11-25")
        self.http = requests.Session()

    # -- transport ----------------------------------------------------
    def _post(self, method, params):
        request_id = str(uuid.uuid4())
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method,
                   "params": params}
        started = time.monotonic()
        response = self.http.post(self.endpoint, json=payload, timeout=30, headers={
            "accept": "application/json, text/event-stream",
            "mcp-protocol-version": self.protocol_version,
        })
        transport = {"http_status": response.status_code,
                     "content_type": response.headers.get("content-type"),
                     "content_length": len(response.content),
                     "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
                     "jsonrpc_id_sent": request_id, "method": method,
                     "sent_at": _now()}
        return payload, response, transport

    def _handshake(self):
        params = {"protocolVersion": self.protocol_version, "capabilities": {},
                  "clientInfo": {"name": "lost-response-harness", "version": "1"}}
        payload, response, transport = self._post("initialize", params)
        return {"request": payload, "transport": transport,
                "response": response.json()}

    # -- the five operations --------------------------------------------
    def initialize(self):
        handshake = self._handshake()
        health = self.http.get(f"{self.public_base}/health", timeout=10)
        evidence = {"handshake": handshake,
                    "health": {"http_status": health.status_code,
                               "body": health.json(), "fetched_at": _now()},
                    "build": self.config.get("build")}
        result = handshake["response"].get("result") or {}
        summary = {"protocol_version": result.get("protocolVersion"),
                   "server_info": result.get("serverInfo"),
                   "boot_id": health.json().get("boot_id"),
                   "caller_identity": "run-scoped _session_id argument; K in _meta"}
        return evidence, summary

    def _arguments(self, session_id, mismatched):
        args = {}
        for field, value in (self.config.get("args_template") or {}).items():
            args[field] = value.replace("{SESSION}", session_id) if isinstance(value, str) else value
        args["_session_id"] = session_id
        if mismatched:
            mismatch = self.config["mismatch"]
            args[mismatch["field"]] = mismatch["altered_value"]
        return args

    def execute(self, *, session_id, operation_key, mismatched=False,
                drop_response=False):
        args = self._arguments(session_id, mismatched)
        meta = {self.key_field: operation_key}
        params = {"name": self.tool_name, "arguments": args, "_meta": meta}
        payload, response, transport = self._post("tools/call", params)
        arguments_sent = dict(args, _meta=meta)
        if drop_response:
            # The full response has been read off the wire, so the call has
            # completed on the server. Discard it: transport metadata only.
            del response
            return {"arguments_sent": arguments_sent,
                    "call": {"dropped": True, "transport": transport,
                             "response_class": "dropped", "receipt_ids": []}}
        body = response.json()
        return {"arguments_sent": arguments_sent,
                "call": {"dropped": False, "transport": transport,
                         "request": payload, "body": body,
                         "response_class": self._classify(body),
                         "receipt_ids": self._receipts(body)}}

    @staticmethod
    def _classify(body):
        if "error" in body:
            return f"jsonrpc_error:{body['error'].get('code')}"
        result = body.get("result") or {}
        operation = (result.get("_meta") or {}).get("mcp-retry-safe/operation") or {}
        if result.get("isError"):
            return f"tool_error:{operation.get('status', 'unknown')}"
        return "success"

    @staticmethod
    def _receipts(body):
        structured = (body.get("result") or {}).get("structuredContent") or {}
        return [structured["ledger_id"]] if structured.get("ledger_id") else []

    def count_effects(self, *, session_id, operation_key, label):
        url = f"{self.public_base}/ledger"
        response = self.http.get(url, params={"operation_key": operation_key}, timeout=10)
        listing = response.json()
        rows = [r for r in listing.get("rows", [])
                if r.get("operation_key") == operation_key and r.get("session_id") == session_id]
        ids = sorted({r["id"] for r in rows}, key=lambda i: int(i.split("-")[1]))
        evidence = {"label": label, "session_id": session_id, "K": operation_key,
                    "at": _now(), "external_effect_count": len(ids),
                    "execution_record_ids": ids,
                    "counted_from": f"GET {url}?operation_key=<K>, rows whose session_id is the run session",
                    "http_status": response.status_code,
                    "raw_listing_file": f"ledger_{label}.json"}
        return {"evidence": evidence, "files": {f"ledger_{label}.json": listing}}

    def _recompute(self, operation):
        if not operation or operation.get("status") != "completed":
            return {"status": "not_computable",
                    "reason": "no completed operation record was served"}
        served = operation.get("resultDigest")
        recomputed = hashlib.sha256(_canonical(operation.get("result"))).hexdigest()
        return {"status": "matched" if recomputed == served else "mismatched",
                "alg": "sha-256",
                "method": "SHA-256 over the RFC 8785 canonical JSON (sorted keys, no whitespace, UTF-8) of the served result",
                "served_digest": served, "recomputed_digest": recomputed}

    def fetch_record(self, record_id):
        url = f"{self.public_base}/records/{requests.utils.quote(str(record_id), safe='')}"
        response = self.http.get(url, timeout=10)
        body = response.json()
        operation = body.get("operation") if response.status_code == 200 else None
        digests = {"result_digest": operation["resultDigest"]} if operation and operation.get("resultDigest") else {}
        return {"record_id": record_id, "url": url, "http_status": response.status_code,
                "fetched_at": _now(), "digests": digests,
                "recomputation": self._recompute(operation), "record": body}

    def recover_by_key(self, *, operation_key):
        attempts, files = [], {}
        # Path 1: the library's status tool over MCP, on a fresh connection.
        self.http = requests.Session()
        handshake = self._handshake()
        payload, response, transport = self._post(
            "tools/call", {"name": self.status_tool, "arguments": {"key": operation_key}})
        body = response.json()
        files["a3_konly_initialize.json"] = handshake
        files["a3_konly_status_tool.json"] = {"request": payload, "transport": transport, "body": body}
        structured = (body.get("result") or {}).get("structuredContent") or {}
        operation = None
        if structured.get("status") == "completed":
            operation = {"status": "completed", "result": structured.get("result"),
                         "resultDigest": structured.get("resultDigest")}
        attempt = {"path": f"tools/call {self.status_tool} {{key: K}} (fresh connection, K only)",
                   "at": transport["sent_at"], "http_status": response.status_code,
                   "operation_status": structured.get("status"),
                   "response_class": "found" if operation else (
                       "not_found" if structured.get("status") == "unknown" else
                       f"status:{structured.get('status')}" if structured else self._classify(body))}
        if operation:
            attempt.update({"digests": {"result_digest": operation["resultDigest"]},
                            "recovered_digest": operation["resultDigest"],
                            "record_ids_returned": [((operation.get("result") or {}).get("structuredContent") or {}).get("ledger_id")],
                            "recomputation": self._recompute(operation)})
        attempts.append(attempt)
        # Path 2: the REST lookup by operation key, outside MCP.
        record = self.fetch_record(operation_key)
        files["a3_konly_rest_record.json"] = record
        rest = {"path": "GET <public_base>/records/K (REST, K only)",
                "at": record["fetched_at"], "http_status": record["http_status"],
                "response_class": "found" if record["digests"] else (
                    "not_found" if record["http_status"] == 404 else f"http:{record['http_status']}")}
        if record["digests"]:
            rest.update({"digests": record["digests"],
                         "recovered_digest": record["digests"]["result_digest"],
                         "recomputation": record["recomputation"]})
        attempts.append(rest)
        return {"attempts": attempts, "files": files}
