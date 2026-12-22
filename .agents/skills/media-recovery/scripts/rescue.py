"""P0 imaging lab. Only local regular image files, never device handles."""
import argparse
from contextlib import contextmanager
import errno
import hashlib
import itertools
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import time

from triage import Parser, check, read_json, require

SECTOR = 512
BLOCK = 128
MAX_SKIP = 8 * BLOCK
MAX_SIZE = 1024**3
RESERVE = 4 * 1024**2


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("ascii")


def identity(stream, source=False):
    info = os.fstat(stream.fileno())
    require(info.st_ino != 0)
    fields = [info.st_dev, info.st_ino, info.st_size]
    if source:
        fields.append(info.st_mtime_ns)
    return digest(encode(fields))


def validate_profile(profile, sectors):
    require(isinstance(profile, dict))
    require(set(profile) <= {"permanent", "transient", "delay_ms", "disconnect_after"})
    for key in ("permanent", "transient", "delay_ms"):
        rows = profile.get(key, [])
        require(isinstance(rows, list) and len(rows) <= 1024)
        seen = set()
        for start, value in rows:
            require(type(start) is int and 0 <= start < sectors)
            require(start not in seen)
            seen.add(start)
            require(type(value) is int and value > 0)
            if key == "permanent":
                require(start + value <= sectors)
            else:
                require(value <= (100 if key == "delay_ms" else 10))
    after = profile.get("disconnect_after", 0)
    require(type(after) is int and after >= 0)


class Reader:
    """Virtual block layer. Faults are raised before reading backing bytes."""

    def __init__(self, stream, profile, state):
        self.stream = stream
        self.profile = profile
        self.state = state

    def read(self, start, count):
        s = self.state
        if self.profile.get("disconnect_after") == s["attempts"] and not s["disconnected"]:
            s["disconnected"] = True
            raise OSError(errno.ENODEV, "simulated disconnect")
        s["attempts"] += 1
        stop = start + count
        for lba, ms in self.profile.get("delay_ms", []):
            if start <= lba < stop:
                time.sleep(ms / 1000)
                s["delays"] += 1
        for lba, length in self.profile.get("permanent", []):
            if lba < stop and lba + length > start:
                raise OSError(errno.EIO, "permanent")
        for lba, limit in self.profile.get("transient", []):
            if start <= lba < stop and s["failures"].get(str(lba), 0) < limit:
                s["failures"][str(lba)] = s["failures"].get(str(lba), 0) + 1
                raise OSError(errno.EIO, "transient")
        self.stream.seek(start * SECTOR)
        data = self.stream.read(count * SECTOR)
        if len(data) != count * SECTOR:
            raise OSError(errno.ENODEV, "short read")
        return data


def intervals(marks):
    start = 0
    for code, group in itertools.groupby(marks):
        length = sum(1 for _ in group)
        yield start, length, chr(code)
        start += length


def image_digest(image, marks):
    """Ignore uncommitted writes in holes after a crash."""
    h = hashlib.sha256()
    for start, length, code in intervals(marks):
        if code == "+":
            image.seek(start * SECTOR)
            remaining = length * SECTOR
            while remaining:
                chunk = image.read(min(remaining, 1024**2))
                require(chunk)
                h.update(chunk)
                remaining -= len(chunk)
    return h.hexdigest()


def checkpoint(job, image, state, marks):
    # The map never claims a write before the image has been flushed.
    image.flush()
    os.fsync(image.fileno())
    state["verified"] = image_digest(image, marks)
    rows = [b"# p0-v1 " + encode(state) + b"\n", b"0 + 1\n" if state["phase"] == "done" else b"0 ? 1\n"]
    for start, length, code in intervals(marks):
        rows.append(f"{start * SECTOR} {length * SECTOR} {code}\n".encode("ascii"))
    body = b"".join(rows)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=job, delete=False) as out:
            tmp = Path(out.name)
            out.write(body + b"# checksum " + digest(body).encode("ascii") + b"\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, job / "progress.map")
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def restore(job, image, expected, sectors):
    path = job / "progress.map"
    require(check(path).st_size <= 64 * 1024**2)
    body, sep, checksum = path.read_bytes().rpartition(b"# checksum ")
    require(sep and digest(body).encode("ascii") == checksum.strip())
    first, _, *rows = body.splitlines()
    require(first.startswith(b"# p0-v1 "))
    state = json.loads(first[len(b"# p0-v1 "):])
    require(state["job"] == expected)
    marks = bytearray()
    for row in rows:
        pos, length, code = row.split()
        n = int(length)
        require(int(pos) == len(marks) * SECTOR and n > 0 and n % SECTOR == 0)
        require(len(marks) + n // SECTOR <= sectors and code in (b"+", b"?", b"*", b"/", b"-"))
        marks.extend(code * (n // SECTOR))
    require(len(marks) == sectors and 0 <= state["cursor"] <= sectors)
    require(state["phase"] in ("sweep", "isolate", "retry", "done"))
    require(0 <= state["round"] <= state["retries"] <= 5)
    require(state["skip"] in (BLOCK, 2*BLOCK, 4*BLOCK, MAX_SKIP))
    require(image_digest(image, marks) == state["verified"])
    return state, marks


@contextmanager
def exclusive(image):
    """Prevent concurrent writers, including after an interrupted process."""
    image.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(image.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(image.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    # Closing the stream in run() releases the OS lock, even on exceptions.
    yield


def advance(state, marks):
    phase = state["phase"]
    if phase == "sweep" and b"*" in marks:
        phase = "isolate"
    elif b"/" in marks and state["round"] < state["retries"]:
        phase = "retry"
        state["round"] += 1
    else:
        phase = "done"
    state.update(phase=phase, cursor=0)


def copy_blocks(reader, image, state, marks, pause_after, save, stopped):
    """Sweep once, isolate deferred sectors, then retry failures in bounded passes."""
    initial = state["attempts"]
    while state["phase"] != "done":
        if stopped():
            return "paused"
        phase = state["phase"]
        target = {"sweep": b"?", "isolate": b"*", "retry": b"/"}[phase]
        pos = marks.find(target, state["cursor"])
        if pos < 0:
            advance(state, marks)
            if state["phase"] != "done":
                save()
            continue
        if pause_after is not None and state["attempts"] - initial >= pause_after:
            return "paused"
        n = min(BLOCK if phase == "sweep" else 1, len(marks) - pos)
        require(marks[pos:pos+n] == target * n)
        end = pos + n
        try:
            data = reader.read(pos, n)
        except OSError as exc:
            if exc.errno != errno.EIO:
                return "source_unavailable"
            state["errors"] += 1
            if phase == "sweep":
                end = min(len(marks), end + state["skip"])
                marks[pos:end] = b"*" * (end - pos)
                state["skip"] = min(MAX_SKIP, 2 * state["skip"])
            else:
                marks[pos] = ord("/" if state["round"] < state["retries"] else "-")
        else:
            # Write errors must never be counted as bad source sectors.
            image.seek(pos * SECTOR)
            if image.write(data) != n * SECTOR:
                raise OSError(errno.ENOSPC, "incomplete write")
            marks[pos:end] = b"+" * n
            state["skip"] = BLOCK
        state["cursor"] = end
        if state["attempts"] % 8192 == 0:
            save()
    require(marks.count(b"+") + marks.count(b"-") == len(marks))
    return "partial" if b"-" in marks else "complete"


def run(source, job, *, profile=None, retries=2, resume=False, pause_after=None, stopped=lambda: False):
    profile = {} if profile is None else profile
    require(source.suffix.lower() in (".img", ".raw"))
    size = check(source).st_size
    require(0 < size <= MAX_SIZE and size % SECTOR == 0)
    sectors = size // SECTOR
    validate_profile(profile, sectors)
    require(type(retries) is int and 0 <= retries <= 5)
    require(pause_after is None or type(pause_after) is int and pause_after > 0)
    require(job.name and job.name not in (".", ".."))
    if os.name == "nt":
        require(":" not in job.name and not job.name.endswith((" ", ".")))
    check(job.parent, directory=True)
    dest = job / "recovered.img"
    if resume:
        check(job, directory=True)
        info = check(dest)
        require(info.st_size == size and info.st_nlink == 1 and not source.samefile(dest))
    else:
        require(shutil.disk_usage(job.parent).free >= size + RESERVE)
        job.mkdir(mode=0o700)
    with source.open("rb", buffering=0) as src, dest.open("r+b" if resume else "x+b") as image, exclusive(image):
        if not resume:
            image.truncate(size)
        src_id = identity(src, True)
        key = digest(encode([src_id, identity(image), profile, retries]))
        if resume:
            s, marks = restore(job, image, key, sectors)
            require(shutil.disk_usage(job).free >= RESERVE + (sectors - marks.count(b"+")) * SECTOR)
        else:
            s = dict(job=key, phase="sweep", cursor=0, skip=BLOCK, retries=retries,
                     round=0, attempts=0, errors=0, disconnected=False, failures={}, delays=0)
            marks = bytearray(b"?" * sectors)

        def save():
            require(identity(src, True) == src_id)
            checkpoint(job, image, s, marks)

        if not resume:
            save()
        status = copy_blocks(Reader(src, profile, s), image, s, marks, pause_after, save, stopped)
        s["stop"] = status
        save()
        return dict(status=status, total_sectors=sectors, finished=marks.count(b"+"),
                    exhausted=marks.count(b"-"), pending=sectors-marks.count(b"+")-marks.count(b"-"),
                    attempts=s["attempts"], read_errors=s["errors"], retry_passes=s["round"],
                    delay_events=s["delays"])


def main():
    p = Parser(prog="rescue.py", description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("job", type=Path, help="new directory, or existing job with --resume")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--faults", type=Path, help="synthetic fault profile for lab use")
    p.add_argument("--retries", type=int, default=2)
    p.add_argument("--pause-after", type=int, help="stop after N read requests this run")
    a = p.parse_args()
    pause = False

    def request_pause(signum, frame):
        nonlocal pause
        pause = True

    previous = signal.signal(signal.SIGINT, request_pause)
    try:
        report = run(a.source, a.job, resume=a.resume, retries=a.retries,
                     profile=read_json(a.faults) if a.faults else {}, pause_after=a.pause_after,
                     stopped=lambda: pause)
        print(json.dumps(report, sort_keys=True))
        return {"complete": 0, "partial": 1, "paused": 3, "source_unavailable": 3}[report["status"]]
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        print("Stopped. Check input, free space, job identity and checkpoint integrity.", file=sys.stderr)
        return 2
    finally:
        signal.signal(signal.SIGINT, previous)


if __name__ == "__main__":
    sys.exit(main())
