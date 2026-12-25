"""P1.5 Windows acquisition. Use a private local NTFS job and explicit byte ranges."""
from bisect import bisect_right
from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import device
from device import Stop, guard, RESERVE
from rescue import digest, encode, exclusive, identity
from triage import Parser, check, json_map, read_json
from win_disk import WindowsDisk, sparse


class Spans:
    """Sorted union of half-open byte ranges with prefix lengths."""
    def __init__(self, ranges):
        self.edges, self.prefix = [], [0]
        for a, b in sorted(ranges):
            if self.edges and a <= self.edges[-1]:
                self.edges[-1] = max(b, self.edges[-1])
            else:
                self.edges.extend((a, b))
        for a, b in zip(self.edges[::2], self.edges[1::2]):
            self.prefix.append(self.prefix[-1] + b-a)

    def contains(self, pos):
        return bisect_right(self.edges, pos) % 2 == 1

    def before(self, pos):
        i = bisect_right(self.edges, pos)
        return self.prefix[i//2] + (pos-self.edges[i-1] if i % 2 else 0)

    def count(self, rows):
        return sum(self.before(p+n)-self.before(p) for p, n, s, _ in rows if s == "+")


def ranges(path, size, unit):
    return range_groups(read_json(path), size, unit)


def range_groups(groups, size, unit):
    guard(isinstance(groups, list) and groups, "empty_selection")
    spans, priorities = [], []
    for group in groups:
        first = len(spans)
        guard(isinstance(group, list) and group, "invalid_group")
        for pair in group:
            guard(isinstance(pair, list) and len(pair) == 2, "invalid_span")
            a, n = pair
            guard(type(a) is int and type(n) is int and 0 <= a < a+n <= size, "invalid_span")
            spans.append((a//unit*unit, ((a+n+unit-1)//unit)*unit))
        current = Spans(spans[first:])
        priorities.append((current.prefix[-1], list(zip(current.edges[::2], current.edges[1::2]))))
    result = Spans(spans)
    result.groups = priorities
    return result


def legacy(data, size, unit):
    guard(json_map(data)["mapped_bytes"] == size, "legacy_capacity")
    counts = dict.fromkeys(("+", "*", "?", "-"), 0)
    cursor, good = 0, []
    for a, b, code in data["intervals"]:
        guard(type(a) is int and type(b) is int and a == cursor and a < b <= size
              and b % unit == 0 and code in counts, "legacy_interval")
        counts[code] += b-a
        if code == "+":
            good.append((a, b))
        cursor = b
    fields = ("rescued_bytes", "skipped_bytes", "untested_bytes", "bad_bytes")
    guard(cursor == size and list(counts.values()) == [data["stats"][k] for k in fields],
          "legacy_totals")
    return Spans(good)


def plan(rows, wanted, avoid, old):
    edges = sorted(set(wanted.edges + avoid.edges + old.edges))
    pieces, selected = [], []
    for pos, size, state, sha in rows:
        end = pos + size
        if state == "+":
            pieces.append((pos, size, state, sha))
        i = bisect_right(edges, pos)
        for right in edges[i:bisect_right(edges, end-1)] + [end]:
            active = wanted.contains(pos) and not avoid.contains(pos)
            if active:
                selected.append((pos, right))
            if state != "+":
                pieces.append((pos, right-pos, state if active else "!" + state, sha))
            pos = right
    return pieces, Spans(selected)


def offline(base, legacy_map, unit, targets, skip):
    """Estimate gaps without discovering a device or reading the image payload."""
    guard(base and legacy_map and unit in (512, 4096), "offline_inputs_required")
    info = check(base)
    size = info.st_size
    old = legacy(read_json(legacy_map), size, unit)
    wanted = ranges(targets, size, unit) if targets else Spans([(0, size)])
    avoid = ranges(skip, size, unit) if skip else Spans([])
    _, selected = plan([(0, size, "?", "-")], wanted, avoid, old)
    inherited = sum(old.before(b)-old.before(a) for a, b in
                    zip(selected.edges[::2], selected.edges[1::2]))
    return dict(requested_bytes=wanted.prefix[-1], avoided_bytes=wanted.prefix[-1]-selected.prefix[-1],
                provisional_bytes=inherited, unconfirmed_bytes=selected.prefix[-1]-inherited,
                image_newer_than_map=info.st_mtime_ns > check(legacy_map).st_mtime_ns)


def publish(path, image, data, meter=None):
    if meter:
        meter.call("flush",os.fsync,image.fileno())
        meter.call("sync",publish_map,path,data)
    else:
        os.fsync(image.fileno())
        publish_map(path,data)


def publish_map(path, data):
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            guard(tmp.write(data) == len(data), "map_write")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def execute(disk, token, safe, *, wanted, avoid=None, seconds=60, resume=False, refine=False,
            base=None, legacy_map=None, accept=False, stopped=lambda: False, adaptive=False,
            meter=None, expected_map=None, reverse=False, base_id=None):
    guard(not reverse or adaptive,"reverse_requires_adaptive")
    guard(not meter or (base is None and avoid is None), "meter_requires_selection")
    guard(safe and token == disk.token, "review_required")
    guard(0 < seconds <= 86400, "invalid_budget")
    guard(not refine or resume, "resume_required")
    guard(not adaptive or hasattr(wanted, "groups"), "adaptive_requires_ranges")
    guard((base is None) == (legacy_map is None) and (base is not None) == accept,
          "legacy_review_required")
    old, binding = Spans([]), None
    if base is not None:
        guard(check(base).st_size == disk.size, "legacy_capacity")
        data = read_json(legacy_map)
        old = legacy(data, disk.size, disk.unit)
    with (base.open("rb") if base else nullcontext()) as stream:
        if stream:
            binding = [identity(stream, source=True), digest(encode(data))]
        return acquire(disk, wanted, avoid or Spans([]), seconds, resume, refine, old,
                       stream, binding, stopped, adaptive, meter, expected_map, reverse, base_id)


def acquire(disk, wanted, avoid, seconds, resume, refine, old, stream, binding, stopped, adaptive,
            meter=None, expected_map=None, reverse=False, base_id=None):
    out, path = disk.job / "recovered.img", disk.job / "progress.map"
    version = "windows-v1-legacy" if binding else "windows-v1"
    free = lambda: shutil.disk_usage(disk.job.parent).free
    with disk.connect():
        if resume:
            check(disk.job, directory=True)
            prior = check(out)
            guard(prior.st_nlink == check(path).st_nlink == 1 and prior.st_size == disk.size,
                  "wrong_image")
        else:
            guard(free() >= RESERVE, "space")
            disk.job.mkdir()
        with out.open("r+b" if resume else "x+b", buffering=0) as image, exclusive(image):
            if resume:
                guard(os.path.samestat(os.fstat(image.fileno()), prior), "image_changed")
            else:
                if os.name=="nt":
                    sparse(image, disk.size)
                else:
                    image.truncate(disk.size)
            key = digest(encode([disk.key, identity(image), binding]))

            def save(rows, reason):
                if binding:
                    guard(identity(stream, source=True) == binding[0], "base_changed")
                rows = [(a, n, s.lstrip("!"), h) for a, n, s, h in rows]
                provisional = old.count(rows)
                if provisional and reason == "finished":
                    reason = "provisional"
                note = f"{reason} provisional_bytes={provisional}"
                if base_id:
                    note += " base="+base_id
                if meter and reason != "created":
                    data = meter.call("map",device.checkpoint,key,rows,note,version)
                    publish(path,image,data,meter)
                    meter.checkpoint()
                else:
                    publish(path, image, device.checkpoint(key, rows, note, version))

            if resume:
                with path.open("rb") as f:
                    raw = f.read(RESERVE)
                    guard(expected_map is None or digest(raw)==expected_map,"stale_patch")
                    if base_id or b" base=" in raw.partition(b"\n")[0]:
                        guard(base_id,"bound_patch_requires_project")
                        guard(("base="+base_id).encode() in raw.split(b"\n",1)[0].split(),
                              "base_mismatch")
                    rows = device.restore(raw, image, key, disk, version)
            else:
                rows = [(0, disk.size, "?", "-")]
                save(rows, "created")
            parts, selected = plan(rows, wanted, avoid, old)
            guard(not refine or all(s != "?" for _, _, s, _ in parts), "finish_selection_first")

            class Reader:
                size, unit = disk.size, disk.unit
                source_requests = inherited = 0

                def read(self, pos, n):
                    if old.contains(pos):
                        guard(old.before(pos+n)-old.before(pos) == n, "legacy_boundary")
                        try:
                            stream.seek(pos)
                            data = stream.read(n)
                        except OSError:
                            raise Stop("legacy_unavailable") from None
                        guard(len(data) == n, "legacy_truncated")
                        self.inherited += n
                        return data
                    self.source_requests += 1
                    return disk.read(pos, n)

            reader = Reader()
            deadline = time.monotonic() + seconds
            def expired():
                return stopped() or time.monotonic() >= deadline

            if adaptive:
                from adaptive import copy
                if meter:
                    target = "*" if refine else "?"
                    guard(sum(n for _,n,s,_ in parts if s==target)==wanted.prefix[-1],
                          "stale_patch")
                    meter.start(disk,wanted)
                available = (lambda:meter.call("space",free)) if meter else free
                result = copy(reader, image, parts, save, available, expired,
                              refine=refine, groups=wanted.groups, meter=meter, reverse=reverse)
                if meter:
                    result["timing"] = meter.finish()
            else:
                if meter:
                    target = "*" if refine else "?"
                    pending = Spans((p,p+n) for p,n,state,_ in parts if state==target)
                    guard(pending.prefix[-1],"no_matching_work")
                    meter.start(disk,pending)
                result = device.copy(reader, image, parts, save, free, expired, refine=refine,meter=meter)
                if meter:
                    result["timing"] = meter.finish()
            gained = result["finished_bytes"] - sum(n for _, n, s, _ in rows if s == "+")
            result.update(requested_bytes=wanted.prefix[-1], selected_bytes=selected.prefix[-1],
                          avoided_bytes=wanted.prefix[-1]-selected.prefix[-1],
                          selected_pending=selected.prefix[-1]-selected.count(rows)-gained,
                          source_requests=reader.source_requests, new_source_bytes=gained-reader.inherited,
                          provisional_bytes=old.count(rows)+reader.inherited)
            if result["provisional_bytes"] and result["status"] == "finished":
                result["status"] = "provisional"
            return result


def main():
    parser = Parser(prog="windows.py", description=__doc__)
    parser.add_argument("action", choices=("plan", "inspect", "copy"))
    parser.add_argument("job", type=Path, nargs="?")
    parser.add_argument("--unit", type=int, choices=(512, 4096))
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--number", type=int)
    source.add_argument("--vhd", type=Path)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--whole", action="store_true")
    scope.add_argument("--ranges", type=Path)
    scope.add_argument("--history", type=Path)
    parser.add_argument("--avoid", type=Path)
    parser.add_argument("--base", type=Path)
    parser.add_argument("--legacy-map", type=Path)
    parser.add_argument("--accept-legacy", action="store_true")
    parser.add_argument("--confirm")
    parser.add_argument("--safe-to-read", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--refine", action="store_true")
    parser.add_argument("--adaptive", action="store_true")
    parser.add_argument("--seconds", type=int, default=60)
    args = parser.parse_args()
    stop = False

    def pause(*_):
        nonlocal stop
        stop = True

    try:
        if args.action == "plan":
            guard(not args.job and not args.vhd and args.number is None, "offline_only")
            guard(args.ranges or args.whole, "selection_required")
            print(json.dumps(offline(args.base, args.legacy_map, args.unit, args.ranges, args.avoid)))
            return 0
        guard(args.job and not args.unit, "job_required_use_detected_unit")
        disk = WindowsDisk(args.job, args.number, args.vhd)
        if args.action == "inspect":
            print(json.dumps(dict(capacity=disk.size, logical_sector=disk.unit,
                                  confirm=disk.token, free=shutil.disk_usage(disk.job.parent).free)))
            return 0
        guard(args.ranges or args.whole or args.history, "selection_required")
        if args.history:
            from history import reviewed_ranges
            guard(not (args.base or args.legacy_map or args.accept_legacy), "fresh_patch_required")
            wanted = reviewed_ranges(args.history, disk, args.resume, args.refine)
        else:
            wanted = ranges(args.ranges, disk.size, disk.unit) if args.ranges else Spans([(0, disk.size)])
        avoid = ranges(args.avoid, disk.size, disk.unit) if args.avoid else None
        signal.signal(signal.SIGINT, pause)
        result = execute(disk, args.confirm, args.safe_to_read, wanted=wanted, avoid=avoid,
                         seconds=args.seconds, resume=args.resume, refine=args.refine,
                         base=args.base, legacy_map=args.legacy_map, accept=args.accept_legacy,
                         stopped=lambda: stop, adaptive=args.adaptive)
        print(json.dumps(result))
        return {"finished": 0, "partial": 1, "provisional": 1}.get(result["status"], 3)
    except Stop as exc:
        print(json.dumps(dict(stopped=str(exc))), file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError, subprocess.SubprocessError):
        print('{"stopped":"check_inputs_or_destination"}', file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
