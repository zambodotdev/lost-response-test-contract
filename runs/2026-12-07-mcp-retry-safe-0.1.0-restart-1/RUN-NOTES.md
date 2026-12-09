# Run notes: mcp-retry-safe 0.1.0, PostgresStore, A5 across a restart

Pinned versions:
- **Contract and driver:** zambodotdev/lost-response-test-contract at a57532d. CONTRACT.md and the driver are unchanged; this run adds only the `mcp_retry_safe` adapter and its config.
- **System under test:** mcp-retry-safe 0.1.0 (github.com/ogdevhq/mcp-retry-safe, not yet on npm), library and contract server at commit 845d35a: `contract/server.ts` serving one tool, `charge_card`, through `retrySafe()` over Streamable HTTP. The store is `PostgresStore` on PGlite with its data on disk (`contract/.data`), retention 72 h. Bound to 127.0.0.1 only.
- **Environment:** Node.js 26.14.0; Python 3.9.6, requests 2.32.5; macOS.

Timeline (UTC):
- **2026-12-07T20:39:21Z: negative control** (see below), on a scratch data directory and a scratch run directory.
- **2026-12-07T20:39:49Z:** the data directory is deleted and the server started on a fresh one (boot_id `d4dbf119-1360-4a`, booted_at 20:39:51.526Z, as recorded in `00_initialize.json`).
- **2026-12-07T20:39:54Z:** A1 to A4 run, and the A5 operation planted: K `lr-op-9c1feb55b6-a1`, session `lr-9c1feb55b6-a1`, ledger row L-1, committed digest 45a0b70b…. due_at is 2026-12-08T20:39:54Z.
- **2026-12-07T23:37:33Z:** the server is stopped (SIGTERM).
- **2026-12-07, about 23:40Z: the working folder was moved** to another path on the same machine. The copy left out `node_modules` and the data directory's empty subdirectories, so the next two starts failed before serving anything:
  - one with ERR_MODULE_NOT_FOUND (no `node_modules`);
  - one with "PGlite failed to initialize" (empty directories missing).
- **2026-12-07T23:41:50Z:** `npm ci` from the lockfile, and the library rebuilt from the same source. The rebuilt `dist/` is byte-identical to a fresh build of commit 845d35a (checked by checksum over every file).
- **2026-12-07T23:42:15Z:** the data directory replaced with a byte copy (`cp -Rp`) of the original, whose file tree was compared and found identical. The server started on it (boot_id `a1fe73dc-a0a6-42`), served one read of `/records/<K>` (status completed, digest 45a0b70b…, ledger rows [L-1]), and was stopped (SIGTERM) a few seconds later. No tool call was made.
- **2026-12-08T20:55:3xZ:** `contract/delayed-leg.sh` stops any server, starts it again on the same data directory (boot_id `82a7b885-c9d2-4f`), runs the probe, then the driver's `--delayed-leg`, then stops the server.
- **2026-12-08T20:55:45Z:** the delayed leg runs, once.

The boot ids after the plant come from the server's own startup line in its log, which is not part of this directory; the log has no timestamps, so the times above are from the operator's session.

How the delayed leg's records were made:
- **The driver records nothing for protection.** `lost_response.py --delayed-leg` scores retry protection from `count_a5_delayed_*.json` and `a5_delayed_retry_*.json`, but does not make those calls.
- **`contract/a5_probe.py` (mcp-retry-safe 845d35a) made them,** live, just before `--delayed-leg` ran, through the same adapter and in the driver's own shapes. The order was:
  1. count;
  2. identical retry (answered `replayed`);
  3. count;
  4. retry with one argument changed (amount 1999 → 2999, the configured mismatch; refused as `binding_mismatch`);
  5. count.
- **Everything else is the driver's:** the K-only lookup and run-id lookup in `a5_delayed_result.json` are its own legs, and the score comes from `score_a5`.
- **A trial before the real run:** at 20:39:40Z on 2026-12-07 the probe and `--delayed-leg` were tried early against a trial plant, to check the probe's shapes. The driver scored that trial unproven (observed before the delay), as it should. Its data directory was deleted before the real run was planted on a fresh one, and its files are not part of this directory.

The counter:
- **Ledger rows, read over HTTP:** `GET /ledger?operation_key=<K>` on the contract server, counting rows whose session_id is the run session. Each execution of `charge_card` writes one row in the same database as the operation records, so the ledger survives restarts.
- **Local to 127.0.0.1:** third parties can't query it, so every count's raw listing is saved next to it (`ledger_*.json`) for recounting.

Digests: SHA-256 over the RFC 8785 canonical JSON (sorted keys, no whitespace, UTF-8) of the tool result as served, recomputed by the adapter from the served bytes.

Negative control:
- **Setup:** the same server, adapter and config with `CONTRACT_DEFECT=unprotected`, which registers the same tool without the library. Run 403c4c2c91, started 2026-12-07T20:39:21Z, server boot_id `43828054-c317-4e` with `defect: unprotected` in its `/health` (recorded in `negative-control/00_initialize.json`), on a scratch data directory and a scratch run directory.
- **Scores:** A1 fail (effect count 2), A2 fail (the changed retry executed, count 1 → 2), A3 fail (no K-only recovery), A4 pass, A5 unproven (not continued). A1 to A3 failing shows the adapter can see the failures this run is about.
- **Its raw files are in `negative-control/`,** copied unchanged from the scratch run directory after the run, apart from the path edit below.

Edits to the files:
- **The main run: none.** No file outside `negative-control/` has been changed after the driver or the probe wrote it.
- **`negative-control/`: one edit.** In `00_initialize.json`, the server's `data_dir` began with the local path of the operator's scratch folder, which held both the scratch run directory and the scratch data directory. That prefix is replaced with `<run-root>`. No other byte is changed (checked with a recursive diff against the original).
- **No local paths or tokens** remain anywhere in this directory (checked by search). `RESULTS-snippet.md` and `summary.json` were written at plant time, so they show A5 as unproven; the A5 verdict is in `a5_delayed_result.json`.

Result: A1 pass, A2 pass, A3 pass, A4 pass. A5: recovery pass, retry protection pass, overall pass.
