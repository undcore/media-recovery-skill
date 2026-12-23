"""Read offline copies. Emit fixed keys and aggregate values only."""
import argparse
from bisect import bisect_right
from collections import Counter
import json
import os
from pathlib import Path
import re
import stat
import sys


def require(condition):
    if not condition:
        raise ValueError()


def check(path, directory=False):
    """Reject special files, links and Windows reparse points in the path."""
    require(".." not in path.parts)
    if os.name == "nt":
        require(not path.drive or re.fullmatch(r"[a-zA-Z]:", path.drive))
        require(not path.drive or path.root)
        reserved = os.path.isreserved(path) if hasattr(os.path, "isreserved") else path.is_reserved()
        require(":" not in str(path)[len(path.drive):] and not reserved)
    full = path.absolute()
    for part in (*reversed(full.parents), full):
        info = part.lstat()
        require(not stat.S_ISLNK(info.st_mode))
        require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    require(stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
    return info


def lines(path):
    check(path)
    with path.open("rb") as stream:
        while raw := stream.readline(65537):
            require(len(raw) <= 65536)
            yield raw.decode("utf-8-sig").strip()


def summarize(counts):
    total = sum(counts.values())
    require(0 < total <= 2**63 - 1)
    return {"mapped_bytes": total, "states_bytes": counts,
            "all_mapped_bytes_finished": counts["finished"] == total,
            "finished_percent_of_map": round(100 * counts["finished"] / total, 4)}


def json_map(data):
    stats = data["stats"]
    counts = {name: stats[field] for name, field in (
        ("finished", "rescued_bytes"), ("skipped", "skipped_bytes"),
        ("untested", "untested_bytes"), ("bad", "bad_bytes"))}
    require(all(type(n) is int and n >= 0 for n in counts.values()))
    require(type(data["disk_size"]) is int and sum(counts.values()) == data["disk_size"])
    return summarize(counts)


def number(token):
    require(re.fullmatch(r"(?:0[xX][a-fA-F0-9]+|[0-9]+)", token))
    value = int(token, 8 if token.startswith("0") and token.isdigit() else 0)
    require(0 <= value <= 2**63 - 1)
    return value


def read_json(path):
    require(check(path).st_size <= 8 * 1024**2)
    return json.loads(path.read_text(encoding="utf-8-sig"))


def compare_ranges(targets, first, end, starts, ends, details=None):
    """Each target is a nonempty list of [absolute byte offset, length]."""
    require(isinstance(targets, list) and targets)
    counts = dict.fromkeys(("outside_map", "unfinished", "covered"), 0)
    prefix = [0]
    for left, right in zip(starts, ends):
        prefix.append(prefix[-1] + right - left)

    def unfinished_before(x):
        i = bisect_right(ends, x)
        return prefix[i] + (max(0, x - starts[i]) if i < len(starts) else 0)

    for target in targets:
        require(isinstance(target, list) and target)
        outside = unfinished = finished = 0
        for span in target:
            require(isinstance(span, list))
            pos, size = span
            require(type(pos) is int and type(size) is int)
            require(pos >= 0 and size > 0 and pos + size <= 2**63 - 1)
            inside = max(0, min(pos + size, end) - max(pos, first))
            missing = unfinished_before(pos + size) - unfinished_before(pos)
            outside += size - inside
            unfinished += missing
            finished += inside - missing
        label = "outside_map" if outside else "unfinished" if unfinished else "covered"
        counts[label] += 1
        if details is not None:
            previous = -1
            for pos, size in sorted(target):
                require(pos >= previous)
                previous = pos + size
            details.append({"finished_bytes": finished, "unfinished_bytes": unfinished,
                            "outside_map_bytes": outside})
    return counts


def read_map(path, ranges=None, details=False):
    if path.suffix.lower() == ".json":
        require(ranges is None)
        return json_map(read_json(path))
    states = {"+": "finished", "?": "non_tried", "*": "non_trimmed",
              "/": "non_scraped", "-": "bad"}
    counts = dict.fromkeys(states.values(), 0)
    header = False
    provisional = None
    first = end = None
    starts, ends = [], []
    for line in lines(path):
        if line.startswith("# windows-v1-legacy "):
            require(not header and provisional is None)
            marker = line.split()[-1]
            require(marker.startswith("provisional_bytes="))
            provisional = number(marker.split("=")[1])
        fields = line.partition("#")[0].split()
        if not fields:
            continue
        if not header:
            require(len(fields) in (2, 3) and fields[1] in (*states, "F", "G"))
            number(fields[0])
            require(len(fields) == 2 or fields[2].isascii() and fields[2].isdigit())
            header = True
            continue
        start, length, state = fields
        start, length = number(start), number(length)
        require(length > 0 and (end is None or start == end))
        if first is None:
            first = start
        end = start + length
        require(end <= 2**63 - 1)
        counts[states[state]] += length
        if ranges is not None and state != "+":
            starts.append(start)
            ends.append(end)
    result = summarize(counts)
    if provisional is not None:
        require(provisional <= counts["finished"])
        result.update(provisional_bytes=provisional,
                      source_bytes=counts["finished"]-provisional)
    if ranges is not None:
        rows = [] if details else None
        result["targets"] = compare_ranges(read_json(ranges), first, end, starts, ends, rows)
        if details:
            result["target_details"] = rows
    return result


PROGRESS = re.compile(
    r"^\[(?:추출 진행|\+)\]\s*(?:추출 세션 완료!\s*)?"
    r"정상파일:\s*([0-9,]+)개[^|]*\|\s*휴지통복구:\s*([0-9,]+)개[^|]*"
    r"\|\s*영구삭제포렌식:\s*([0-9,]+)개")
EVENTS = {
    "starts": "[*] 실제 파일 직접 추출 및 포렌식 복구 시작",
    "read_errors": "[!] 파일 클러스터 읽기 오류",
    "reconnections": "[+] 외장 하드 핸들 재연결 성공",
}


def extraction_events(path):
    for raw in lines(path):
        if not raw:
            continue
        line = re.sub(r"^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\]\s*", "", raw)
        last = next((k for k, v in EVENTS.items() if line.startswith(v)), "other")
        values = None
        match = PROGRESS.match(line)
        if match:
            last = "progress" if line.startswith("[추출 진행]") else "session_ends"
            require(all(re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)", v)
                        for v in match.groups()))
            values = [int(v.replace(",", "")) for v in match.groups()]
            require(max(values) < 2**63)
        elif line.startswith(("[추출 진행]", "[+] 추출 세션 완료!")):
            raise ValueError()
        yield last, values


def extract_log(path):
    events = dict.fromkeys((*EVENTS, "progress", "session_ends", "other"), 0)
    snapshot, last = None, None
    stale = False
    for last, values in extraction_events(path):
        if last == "starts" and snapshot is not None:
            stale = True
        if values is not None:
            snapshot = dict(zip(("regular", "trash", "deleted"), values))
            stale = False
        events[last] += 1
    require(sum(events.values()) > events["other"])
    return {"events": events, "last_snapshot": snapshot, "last_line_kind": last,
            "new_session_since_snapshot": stale}


def signature(head):
    marker = b"HWP Document File" in head
    if head.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
        return "ole_hwp_marker" if marker else "ole"
    if head.startswith(b"%PDF-"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "zip_container"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    return "hwp_marker_only" if marker else "unknown"


def inventory(root, headers):
    check(root, directory=True)
    pending = [root]
    counts = Counter()
    kinds = {}
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISLNK(info.st_mode) or (
                            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                        ):
                            counts["skipped"] += 1
                        elif stat.S_ISDIR(info.st_mode):
                            pending.append(Path(entry.path))
                        elif stat.S_ISREG(info.st_mode):
                            counts["files"] += 1
                            counts["logical_bytes"] += info.st_size
                            counts["empty"] += int(not info.st_size)
                            if headers:
                                path = Path(entry.path)
                                ext = path.suffix.lower().lstrip(".")
                                if ext not in ("bak", "hwp", "pdf", "jpg", "jpeg", "png", "zip"):
                                    ext = "other"
                                with path.open("rb") as stream:
                                    key = signature(stream.read(65536))
                                kinds.setdefault(ext, Counter())[key] += 1
                        else:
                            counts["skipped"] += 1
                    except OSError:
                        counts["errors"] += 1
        except OSError:
            counts["errors"] += 1
    result = {k: counts[k] for k in ("files", "logical_bytes", "empty", "skipped", "errors")}
    if headers:
        result["header_hints"] = kinds
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. Use --help.\n")


def main():
    parser = Parser(prog="triage.py", description=__doc__)
    parser.add_argument("mode", choices=("map", "log", "inventory"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--headers", action="store_true", help="inventory only, read up to 64 KiB per file")
    parser.add_argument("--ranges", type=Path, help="ddrescue map only, grouped absolute byte ranges in JSON")
    parser.add_argument("--details", action="store_true", help="local use only, per-target byte totals in supplied order")
    args = parser.parse_args()
    if ((args.headers and args.mode != "inventory") or (args.ranges and args.mode != "map")
            or (args.details and not args.ranges)):
        parser.error("")
    try:
        if args.mode == "inventory":
            result = inventory(args.path, args.headers)
        elif args.mode == "map":
            result = read_map(args.path, args.ranges, args.details)
        else:
            result = extract_log(args.path)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 1 if result.get("errors") else 0
    except (ValueError, KeyError, TypeError, OSError, RecursionError, OverflowError):
        print("Input unavailable, unsafe or unsupported. Check the offline copy and format.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
