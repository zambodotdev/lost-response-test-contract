# Run notes: Call4Agents at 9ea004e under the tightened driver (d53154d)

The re-run agreed on PR #10. The system under test is the same as in
`runs/2026-12-10-call4agents-9ea004e-restart-1/`; the driver is the only change.

Pinned versions:
- **Contract and driver:** this repository at d53154d (driver tightening, CONTRACT.md freeze note of 2026-12-20).
  `fixtures/harness/lost_response.py`, `fixtures/harness/a5_probe_call4agents.py`,
  `fixtures/harness/adapters/call4agents.py` and `fixtures/call4agents-provider/c4a_provider.py` were byte-identical
  to main (line endings aside) when the run was made. The two configs differ from main only in `effects_db` and
  `start_command`, which held the local path that main writes as `<run-root>`.
- **System under test:** `fixtures/call4agents-provider/c4a_provider.py` with Call4Agents run from source at commit
  9ea004e (the same commit as the 10 Dec record; clean tree, checked again before the delayed leg).
- **Environment:** Windows 10 Pro 10.0.19045; Python 3.12.10; mcp 1.30.0; requests 2.34.2.
- **State:** fresh state directories for both servers (`<run-root>/state/c4a`, `<run-root>/state/control`).

Timeline (UTC):
- **2026-12-20, about 19:02Z:** both servers started on fresh state directories: process 348 (Call4Agents, port
  47410, `server.log`) and process 2300 (negative control, `--no-c4a`, port 47411, `negative-control/server.log`).
- **2026-12-20T19:02:55Z:** A1 to A4 run and the A5 operation planted (run 46533d7099; K `lr-op-46533d7099-a1`,
  session `lr-46533d7099-a1`, row `row-1`, committed digest 2a3b1b37...). due_at 2026-12-21T19:02:55Z.
- **2026-12-20T19:02:56Z:** the negative control runs (run 328ff888be) and its operation is planted.
- **2026-12-21T20:53:10Z:** the probe makes the delayed retries for the Call4Agents run (`a5_probe_log.json`).
- **2026-12-21T20:53:11Z:** the delayed leg runs once for the Call4Agents run, about 25.8 hours after the plant.
- **2026-12-21T20:53:19Z:** the delayed leg runs once for the negative control.

**No restart in this run.** Unlike the 10 Dec record, both server processes ran without a break from the plant to the
delayed leg: each log has one `Started server process` line (348 and 2300). So this A5 shows the record surviving
about 26 hours in one process, not across a restart; the restart case is the 10 Dec record.

How the delayed leg's protection records were made: as on 10 Dec. `a5_probe_call4agents.py` made the counts and the two
retries live, just before `--delayed-leg`, through the same adapter and in the driver's shapes: count (1), identical
retry (`success`), count (1), retry with amount 40 -> 41 (`tool_error:binding_mismatch`), count (1). The probe was run
for the Call4Agents run only. The control's delayed leg therefore has no protection records and its retry protection
is scored `unproven`; its recovery is scored from the driver's own lookup.

Run id, counter and digests: unchanged from the 10 Dec record (see its RUN-NOTES.md).

**One path edit, everywhere:** the local path prefix of the folder that held `runs/` and `state/` is replaced with
`<run-root>`, and the local path of the Call4Agents checkout with `<call4agents checkout>`. No other byte is changed.
