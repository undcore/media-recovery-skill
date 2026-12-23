"""Read-only recovery history adapters. Never return source text or identifiers."""
from collections import Counter
import json

from device import guard
from triage import extraction_events, lines, number, read_json
from windows import Spans


def extraction(path):
    sessions, unknown, current = [], 0, None
    for kind, counts in extraction_events(path):
        if kind == "other":
            unknown += 1
            continue
        if kind == "starts" or current is None or current["closed"]:
            guard(len(sessions) < 100000, "session_limit")
            current = dict(explicit_start=kind == "starts", closed=False, snapshots=0,
                           last_counts=None, read_errors=0, reconnections=0, regressed=False)
            sessions.append(current)
        current["last_event"] = kind
        if counts is not None:
            previous = current["last_counts"]
            if previous and any(a < b for a,b in zip(counts, previous)):
                current["regressed"] = True
            current["snapshots"] += 1
            current["last_counts"] = counts
            current["closed"] = kind == "session_ends"
        elif kind in ("read_errors", "reconnections"):
            current[kind] += 1
    guard(sessions, "unknown_extraction_log")
    return dict(sessions=sessions, unknown_lines=unknown, latest_counts=current["last_counts"],
                interrupted=not current["closed"])


def byte_span(a, b, size):
    guard(type(a) is type(b) is int and 0 <= a < b <= size, "invalid_interval")
    return a,b


def event_class(event, size, good):
    guard(isinstance(event, dict) and event.get("unit","bytes") == "bytes", "invalid_error_unit")
    a, n = event["offset"], event["length"]
    guard(type(a) is type(n) is int, "invalid_error_event")
    a,b = byte_span(a, a+n, size)
    count = good.before(b)-good.before(a)
    return "now_covered" if count == n else "mixed" if count else "uncovered"


def map_info(path, size, good, deferred=None):
    """Call only after files.Image has verified map continuity, size and checkpoints."""
    states, errors, bad = Counter(), Counter(), []
    if path.suffix.lower() == ".json":
        data = read_json(path)
        guard(data.get("unit", "bytes") == "bytes", "invalid_map_unit")
        guard(not ("errors" in data and "error_events" in data), "ambiguous_errors")
        events = data.get("error_events", data.get("errors", []))
        guard(isinstance(events,list), "unsupported_errors")
        for event in events:
            errors[event_class(event, size, good)] += 1
        for a,b,s in data["intervals"]:
            states[s] += b-a
            if deferred is not None and s in ("*", "/"):
                deferred.append((a,b))
            if s == "-":
                bad.append((a,b))
    else:
        header = False
        for line in lines(path):
            parts = line.partition("#")[0].split()
            if not parts:
                continue
            if not header:
                header = True
                continue
            start,length,s = parts
            a, n = number(start), number(length)
            states[s] += n
            if deferred is not None and s in ("*", "/"):
                deferred.append((a,a+n))
            if s == "-":
                bad.append((a,a+n))
    guard(sum(states.values()) == size and states["+"] == good.prefix[-1], "map_changed")
    return dict(states=dict(states), event_coverage=dict(errors)), bad


def copying(path, size, good):
    """JSONL event log or a sequence of Windows/P1 copy summaries."""
    sessions, current = [], None
    for line in lines(path):
        if not line:
            continue
        item = json.loads(line)
        guard(isinstance(item,dict), "invalid_copy_log")
        event = item.get("event")
        if event is None:
            status = item["status"]
            guard(status in ("finished","partial","paused","provisional","error_limit","space",
                             "slow_read","short_read","timeout","disconnected","source_unavailable",
                             "seek_failed","device_changed","device_control_failed","short_metadata",
                             "offline_or_readonly_lost","alignment") and
                  type(item["total_bytes"]) is int and item["total_bytes"] == size, "wrong_copy_source")
            event = "finish" if status == "finished" else "pause"
            item["rescued_bytes"] = item["finished_bytes"]
        guard(event in ("start","checkpoint","read_error","disconnect","reconnect","pause","finish"),
              "unknown_copy_event")
        if event == "start" or current is None or current["closed"]:
            guard(len(sessions) < 100000, "session_limit")
            current = dict(explicit_start=event == "start", rescued_bytes=None,
                           error_coverage=Counter(), disconnects=0, reconnects=0,
                           regressed=False, closed=False)
            sessions.append(current)
        if event == "start":
            guard(type(item["disk_size"]) is int and item["disk_size"] == size, "wrong_copy_source")
        if event in ("checkpoint","pause","finish"):
            count = item["rescued_bytes"]
            guard(type(count) is int and 0 <= count <= size, "invalid_copy_count")
            if event == "finish":
                guard(count == size, "incomplete_finish")
            if count < (current["rescued_bytes"] or 0):
                current["regressed"] = True
            current["rescued_bytes"] = count
            current["closed"] = event in ("pause","finish")
        if event == "read_error":
            current["error_coverage"][event_class(item,size,good)] += 1
        if event in ("disconnect","reconnect"):
            current[event+"s"] += 1
        current["last_event"] = event
    guard(sessions, "empty_copy_log")
    last = current["rescued_bytes"]
    relation = ("unknown" if last is None else "same" if last == good.prefix[-1]
                else "ahead" if last > good.prefix[-1] else "behind")
    return dict(sessions=sessions, latest_vs_map=relation, interrupted=current["last_event"] != "finish")


def exclusions(path, size, unit, filesystem):
    if path is None:
        return [], set()
    data = read_json(path)
    guard(isinstance(data,dict) and data and
          set(data) <= {"bad_intervals","bad_rnums","unit","disk_size"}, "unsupported_exclusions")
    guard(data.get("disk_size",size) == size, "wrong_exclusion_source")
    ranges, ids = data.get("bad_intervals",[]), data.get("bad_rnums",[])
    guard(isinstance(ranges,list) and isinstance(ids,list), "invalid_exclusions")
    guard(not ids or (filesystem == "NTFS" and all(type(x) is int and 0 <= x < 2**48 for x in ids)),
          "invalid_record_ids")
    guard(not ranges or data.get("unit") == "bytes", "explicit_byte_unit_required")
    result = []
    for left,right in ranges:
        a,b = byte_span(left,right,size)
        result.append((a//unit*unit, (b+unit-1)//unit*unit))
    return result, set(ids)


def patch_info(path):
    if not path:
        return Spans([]), []
    deferred, failed = [], []
    for line in lines(path/"progress.map"):
        parts = line.partition("#")[0].split()
        if len(parts) == 3 and parts[2] in ("*","-"):
            a,n,s = parts
            p = int(a)
            (deferred if s == "*" else failed).append((p,p+int(n)))
    return Spans(deferred), failed
