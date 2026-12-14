#!/usr/bin/env python3
"""A5 delayed retry-protection probe for the Call4Agents adapter.

`lost_response.py --delayed-leg` scores retry protection from recorded
files but makes no retries itself. This probe makes them, live, through
the same adapter, in the driver's own shapes, and writes them next to
the plant. Order:

  1. count          -> count_a5_delayed_before_protection.json
  2. identical retry -> a5_delayed_retry_identical.json
  3. count          -> count_a5_delayed_after_identical.json
  4. retry with the configured argument changed
                    -> a5_delayed_retry_mismatched.json
  5. count          -> count_a5_delayed_final.json

Run it at or after the plant's due_at, then run the driver's delayed
leg on the same plant:

  python a5_probe_call4agents.py <run-dir>/a5_plant.json
  python lost_response.py --delayed-leg <run-dir>/a5_plant.json

It refuses to run before due_at (records made early score unproven).
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from adapters import load_adapter  # noqa: E402
from lost_response import RunWriter, _parse_ts, utcnow  # noqa: E402


def main(plant_path):
    plant = json.loads(Path(plant_path).read_text(encoding="utf-8"))
    due = _parse_ts(plant["due_at"])
    if datetime.now(timezone.utc) < due:
        sys.exit(f"not yet: due_at is {plant['due_at']}")
    out = RunWriter(Path(plant_path).parent)
    adapter = load_adapter(plant["adapter"], plant["adapter_config"])
    out.write("a5_delayed_initialize.json", adapter.initialize()[0])
    session, k = plant["session_id"], plant["K"]

    def count(label):
        res = adapter.count_effects(session_id=session, operation_key=k, label=label)
        for name, obj in res["files"].items():
            out.write(name, obj)
        out.write(f"count_{label}.json", res["evidence"])
        return res["evidence"]["external_effect_count"]

    def retry(label, mismatched):
        r = adapter.execute(session_id=session, operation_key=k, mismatched=mismatched,
                            drop_response=False)
        rec = {"label": label, "at": utcnow(), "session_id": session, "K": k,
               "arguments_sent": r["arguments_sent"], "call": r["call"],
               "made_by": "a5_probe_call4agents.py, through the call4agents adapter"}
        out.write(f"{label}.json", rec)
        return r["call"].get("response_class")

    log = {"probe": "a5_probe_call4agents.py", "started_at": utcnow(), "plant": plant_path}
    log["count_before"] = count("a5_delayed_before_protection")
    log["identical_class"] = retry("a5_delayed_retry_identical", False)
    log["count_after_identical"] = count("a5_delayed_after_identical")
    log["mismatched_class"] = retry("a5_delayed_retry_mismatched", True)
    log["count_final"] = count("a5_delayed_final")
    log["finished_at"] = utcnow()
    out.write("a5_probe_log.json", log)
    print(json.dumps(log, indent=2))


if __name__ == "__main__":
    main(sys.argv[1])
