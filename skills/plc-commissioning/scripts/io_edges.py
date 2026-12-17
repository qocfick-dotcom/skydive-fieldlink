"""Summarize digital transitions from ordered JSON lines or S7 poll batches offline."""
import argparse
import json
import sys
from datetime import datetime, timezone


def events(records, point=None, active=None):
    states = {}
    watch, seq, lost = None, None, 0
    for record in records:
        batch = "events" in record
        session = record.get("watch_id", watch)
        drops = record.get("dropped_events", lost)
        if watch is not None and watch != session:
            states.clear()
            seq, lost = None, 0
            drops = record.get("dropped_events", 0)
            yield {"kind": "gap", "reason": "watch_changed"}
        watch = session
        # A ring buffer can evict events the caller already consumed.
        # A continuous cursor proves that no unread event was discarded.
        items = record["events"] if batch else [record]
        continuous = seq is not None and any(i.get("sequence") == seq + 1 for i in items)
        if record.get("gap") or (drops > lost and not continuous):
            states.clear()
            yield {"kind": "gap", "reason": "interrupted_or_dropped"}
        lost = drops
        for item in items:
            number = item.get("sequence")
            if number is not None:
                if seq is not None and number <= seq:
                    continue  # replayed poll events
                if seq is not None and number != seq + 1:
                    states.clear()
                    yield {"kind": "gap", "reason": "sequence_gap"}
                seq = number
            if not batch and item.get("gap") and "value" not in item:
                continue
            key = item.get("address_key") or item.get("point")
            if not key:
                raise ValueError("missing point or address_key")
            if point is not None and key != point:
                continue
            if item.get("data_type", "BOOL").upper() != "BOOL":
                continue
            value = item.get("value")
            if (str(item.get("quality")).lower() != "good" or item.get("ok") is False
                    or not isinstance(value, (bool, int)) or value not in (0, 1)):
                states.pop(key, None)
                yield {"kind": "gap", "point": key, "reason": "invalid_sample"}
                continue
            ts = datetime.fromisoformat(item["timestamp"].replace("Z", "+00:00"))
            if ts.tzinfo is None:
                raise ValueError("use timestamp with time zone")
            ts = ts.astimezone(timezone.utc)
            value = int(value)
            prev = states.get(key)
            if prev and ts < prev[1]:
                yield {"kind": "gap", "point": key, "reason": "time_reversed"}
                prev = None
            if prev is None:
                states[key] = (value, ts, None)
                yield {"kind": "baseline", "point": key, "value": value, "at": item["timestamp"]}
                continue
            old, _, start = prev
            if old == value:
                states[key] = (old, ts, start)
                continue
            edge = {"kind": "edge", "point": key, "at": item["timestamp"],
                    "from": old, "to": value}
            if active is not None:
                if value == active:
                    start = ts
                elif start is not None:
                    edge["observed_ms"] = round((ts - start).total_seconds() * 1000, 3)
                    start = None
            states[key] = (value, ts, start)
            yield edge


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", help="UTF-8 JSON lines, default stdin")
    parser.add_argument("--point", help="exact address_key or point to show")
    parser.add_argument("--active", choices=[0, 1], type=int,
                        help="known active level for this point, for observed durations")
    args = parser.parse_args()
    if args.active is not None and not args.point:
        parser.error("--active requires --point")
    try:
        with open(args.file, encoding="utf-8-sig") if args.file else sys.stdin as stream:
            records = (json.loads(line) for line in stream if line.strip())
            for event in events(records, args.point, args.active):
                print(json.dumps(event, ensure_ascii=False), flush=True)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.error(str(exc))
