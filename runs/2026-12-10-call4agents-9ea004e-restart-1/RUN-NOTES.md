# Run notes: Call4Agents at 9ea004e, example MCP server, A5 across a restart

Pinned versions:
- **Contract and driver:** zambodotdev/lost-response-test-contract at a57532d. CONTRACT.md and the driver are unchanged. This run adds the `call4agents` adapter, its two configs, an A5 probe (`fixtures/harness/a5_probe_call4agents.py`) and the example server (`fixtures/call4agents-provider/`).
- **System under test:** `fixtures/call4agents-provider/c4a_provider.py`, a small MCP server written for this run (official `mcp` Python SDK 1.30.0, FastMCP, Streamable HTTP at `/mcp`, bound to 127.0.0.1 only). Its one write tool, `record_entry`, is wrapped by `call4agents.adapters.mcp.effect`:
  - the key is K (the `operation_key` argument);
  - the run id is `caller:<X-Caller-Id>`, the caller identity header (see "Run id" below).
- **Call4Agents:** the `call4agents` Python package, run from source at commit 9ea004e of its public repository. The version string there is 0.8.0, but the commit is 26 commits after the v0.8.0 tag (the PyPI 0.8.0 release), and the PyPI wheel was not used. The library changes between the tag and 9ea004e are:
  - an experimental `attempt()` API: the tool here does not call it, but the effect wrapper now sets the attempt number it reads on every run;
  - opening an existing record no longer writes its format row (this runs at every server start, including the restart);
  - a warning when the record file is missing but its secret file is still there (checked at start; it did not fire);
  - a change to the `scan` command, not used here.
- **Environment:** Windows 10 Pro 10.0.19045; Python 3.12.10; mcp 1.30.0; requests 2.34.2.

Timeline (UTC):
- **2026-12-10, about 13:24Z:** the server is started on a fresh state directory (process 20388, `server_plant_day.log`). The negative-control server (below) is started on its own port and state directory.
- **2026-12-10T13:26:54Z:** A1 to A4 run, and the A5 operation is planted.
  - K `lr-op-9b50e76319-a1`, session `lr-9b50e76319-a1`, row `row-1`, committed digest 25751e54….
  - due_at is 2026-12-11T13:26:54Z.
- **2026-12-10T13:26:55Z:** the negative control runs.
- **Between the two days:** the plant-day server process ended. Its log was last written at about 13:57Z on 10 Dec. The stop was not planned, and its cause was not recorded.
- **2026-12-11, about 14:24Z:** the server is started again, on the same state directory, with the same code (process 13656, `server_delayed_leg_day.log`).
  - The provider file has the same SHA-256 as on 10 Dec.
  - The Call4Agents checkout was still 9ea004e, with a clean tree.
- **2026-12-11T14:24:43Z:** the probe makes the delayed retries (below).
- **2026-12-11T14:24:47Z:** the delayed leg runs, once. That is about 25 hours after the plant.

How the restart is shown:
- **This server has no boot id.** The restart is shown by the two server logs, which are in this directory. Each begins with uvicorn's `Started server process [<pid>]`: 20388 on 10 Dec, 13656 on 11 Dec.
- **Each log is tied to its run by MCP session id.** The session id in `00_initialize.json` (362aa33f…) appears only in the 10 Dec log. The one in `a5_delayed_initialize.json` (9259d8cb…) appears only in the 11 Dec log.
- **The logs have no timestamps.** The times above come from the files' write times and the operator's session. This is weaker evidence than a boot id served in a response.

How the delayed leg's records were made:
- **The driver records nothing for protection.** `lost_response.py --delayed-leg` scores retry protection from `count_a5_delayed_*.json` and `a5_delayed_retry_*.json`, but does not make those calls.
- **`fixtures/harness/a5_probe_call4agents.py` made them,** live, just before `--delayed-leg` ran, through the same adapter and in the driver's own shapes. The order was:
  1. count (1);
  2. identical retry (answered `success`, outcome `replayed`, row-1);
  3. count (1);
  4. retry with one argument changed (amount 40 → 41, the configured mismatch; refused as `tool_error:binding_mismatch`);
  5. count (1).
- **The probe log is `a5_probe_log.json`.** The probe refuses to run before due_at.
- **Everything else is the driver's:** the K-only lookup and the run-id lookup in `a5_delayed_result.json` are its own legs, and the score comes from `score_a5`.
- **The delayed leg's stdout was not saved.** Its result is in `a5_delayed_result.json`.

Run id:
- **Why not the MCP session:** Call4Agents scopes an explicit key to a run id. The MCP adapter's default run id is the Mcp-Session-Id, so the same K on a new MCP session (a reconnect, a restart, a fresh recovery client) would be a new action and would run again.
- **What the server uses instead:** the caller identity, so the same caller with the same K finds the record on any session and after a restart. K is unique per caller, not across callers.
- **The header is not authenticated** by this example server. The K-only recovery sends it as operation scoping, which A3 allows; it is not authentication.
- **The contract's run-scoped session identity** is the `session` argument. The counter uses it only for attribution (fixtures/README.md rule 3).

The counter:
- **One SQLite row per real execution:** `effects.sqlite`, which the tool body writes one row into each time it really runs. The row holds the result, its canonical JSON text and its SHA-256, in the same transaction.
- **Read directly by the adapter,** with sqlite3 read-only, never through MCP or Call4Agents. It counts rows with operation key K and the run session.
- **Local to the machine:** third parties can't query it, so every count's raw rows are saved next to it (`effects_*_rows.json`) for recounting.

Digests:
- **Committed digest:** written by the tool body into its counter row at commit time. It is SHA-256 over the canonical JSON text of the result (sorted keys, no spaces, UTF-8).
- **Recovered digest:** served by `get_outcome(K)`, which reads only the Call4Agents record. The adapter recomputes it from the served canonical text.
- **What is not independent:** the two digests come from two stores written at two moments, but the same server process and the same `canonical()` function compute both. They are not independent of the server's code.
- **When the adapter answers `found`:** only when the served digest recomputes from the served bytes AND equals the committed digest it reads from the counter row. Anything else gets another class, and each attempt carries both digests.

Not shown by this run:
- **The persistence gap:** the case where the effect committed but the Call4Agents result row was not written was not run.
- **The key helpers' API status:** `get_outcome` computes the Call4Agents key with `call4agents.ledger.effect_key` and `intent_key`, which are not part of the documented stable API.

Negative control:
- **Setup:** the same server with `--no-c4a`, which registers the same tool body without the Call4Agents decorator. It ran on its own port (47411) and state directory, as run ed20eaefc0, started 2026-12-10T13:26:55Z.
- **Scores:**
  - A1 fail: effect count 2, rows row-1 and row-2; the identical retry ran again and answered `success`.
  - A2 fail: the changed retry ran, count 1 → 2.
  - A3 fail: the K-only lookup answered not found.
  - A4 pass.
  - A5 unproven: not continued.
- **Why it matters:** A1 to A3 failing shows the adapter can see the failures this run is about.
- **Its raw files are in `negative-control/`,** with its server log.

Edits to the files:
- **The run folders were renamed for this repository.** They were written as `runs/2026-12-10-call4agents-1` and `runs/2026-12-10-call4agents-control-1`, and `driver_stdout.log` and `a5_probe_log.json` still name those folders.
- **One path edit, everywhere:** the local path prefix of the folder that held `runs/` and `state/` is replaced with `<run-root>`. In the first line of each server log, the local path of the Call4Agents checkout is also replaced with `<call4agents checkout>`. No other byte is changed.
- **One name left as recorded:** `c4a-wt-merge21` in the `build` field is the local folder name of that checkout.
- **Line endings:** the raw outputs and logs were written on Windows with CRLF line endings and are stored here with LF. No digest in the run is computed over a file, so this changes no evidence.
- **No state files are included:** the SQLite stores and Call4Agents' approval secret are left out. No local paths or tokens remain in this directory (checked by search).
- **Snippet and summary show A5 unproven:** `RESULTS-snippet.md` and `summary.json` were written at plant time. The A5 verdict is in `a5_delayed_result.json`.

Result: A1 pass, A2 pass, A3 pass, A4 pass. A5: recovery pass, retry protection pass, overall pass.
