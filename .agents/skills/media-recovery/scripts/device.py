"""P1: guarded Linux x86-64 whole-disk reads into a new regular image."""
import argparse
from collections import deque
from contextlib import contextmanager
import errno
import hashlib
import json
import mmap
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import stat
import sys
import time

from rescue import digest, encode, identity
from triage import Parser, check

MIB = 1024**2
RESERVE = 64*MIB
BATCH = 256*MIB
SYS = Path("/sys/dev/block")


class Stop(Exception):
    pass


def guard(ok, reason):
    if not ok:
        raise Stop(reason)


def get(node, name):
    return (node / name).read_text().strip()


def devno(dev):
    return f"{os.major(dev)}:{os.minor(dev)}"


def mounted():
    result = {}
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        left, right = line.split(" - ", 1)
        fields = left.split()
        result[fields[2]] = (right.split()[0], fields[5].split(","))
    return result


def origin(node):
    return node.parent if (node / "partition").exists() else node


def unique_id(device):
    # Reject generic model-only IDs. A USB bridge's own serial is insufficient.
    vpd = device / "vpd_pg80"
    if vpd.exists():
        page = vpd.read_bytes()
        if len(page) >= 5 and page[1] == 128:
            value = page[4:4+int.from_bytes(page[2:4], "big")].strip(b" \0")
            if len(set(value)) >= 3:
                return digest(value)
    if (device / "wwid").exists():
        try:
            value = get(device, "wwid")
        except OSError:
            value = ""
        if value.startswith(("naa.", "eui.")) and len(set(value[4:])) >= 3:
            return digest(value.encode())
    raise Stop("missing_disk_identifier")


def destination(parent, source):
    info = check(parent, directory=True)
    node = (SYS / devno(info.st_dev)).resolve(strict=True)
    disk = origin(node)
    guard(disk != source, "same_disk")
    guard(re.fullmatch(r"(sd[a-z]+|vd[a-z]+|nvme[0-9]+n[0-9]+)", disk.name)
          and not any((disk / "slaves").iterdir()), "unsupported_destination")
    fs, opts = mounted().get(get(node, "dev"), ("", []))
    guard(fs in ("ext4", "xfs") and "rw" in opts and get(disk, "ro") == "0",
          "destination_filesystem")
    return info


def ioctl_geometry(fd):
    import fcntl
    # Linux x86-64 BLKGETDISKSEQ, BLKGETSIZE64, BLKSSZGET and BLKROGET.
    def read(request, size):
        return int.from_bytes(fcntl.ioctl(fd, request, bytes(size)), "little")
    return (read(0x80081280, 8), read(0x80081272, 8), read(0x1268, 4), read(0x125e, 4))


class Disk:
    def __init__(self, path, job):
        guard(sys.platform == "linux" and platform.machine() == "x86_64", "unsupported_platform")
        guard(re.fullmatch(r"/dev/sd[a-z]+", str(path)), "whole_sd_disk_required")
        guard(job.is_absolute() and job.name and ".." not in job.parts, "absolute_job_required")
        info = path.lstat()
        guard(stat.S_ISBLK(info.st_mode), "not_block_device")
        self.path, self.job = path, job
        self.number = info.st_rdev
        self.node = (SYS / devno(self.number)).resolve(strict=True)
        guard(self.node.name == path.name and origin(self.node) == self.node, "partition")
        self.geometry = (int(get(self.node, "diskseq")), int(get(self.node, "size"))*512,
                         int(get(self.node, "queue/logical_block_size")), int(get(self.node, "ro")))
        _, self.size, self.unit, ro = self.geometry
        guard(ro == 1, "source_not_read_only")
        guard(self.size > 0 and self.unit in (512, 4096) and self.size % self.unit == 0,
              "invalid_capacity")
        device = self.node / "device"
        guard(get(device, "type") == "0" and get(device, "state") == "running", "not_ready")
        self.bus = "usb" if any(re.fullmatch(r"usb\d+", p.name) for p in self.node.parents) else "scsi_ata"
        self.key = digest(encode([unique_id(device), get(device, "model"), self.size, self.unit]))
        self.parent = destination(job.parent, self.node)
        self.token = digest(encode([self.key, str(job), self.parent.st_dev, self.parent.st_ino]))[:20]
        self.check_mounts()

    def check_mounts(self):
        mounts = mounted()
        for part in [self.node] + [n for n in self.node.iterdir() if (n / "partition").exists()]:
            guard(get(part, "dev") not in mounts, "mounted_source")
            guard(not any((part / "holders").iterdir()), "source_in_use")

    def verify(self):
        try:
            guard(ioctl_geometry(self.fd) == self.geometry and
                  self.path.lstat().st_rdev == self.number and
                  int(get(self.node, "diskseq")) == self.geometry[0] and
                  int(get(self.node, "size"))*512 == self.size and
                  get(self.node, "device/state") == "running", "device_changed")
        except OSError as exc:
            raise Stop("disconnected") from exc

    @contextmanager
    def connect(self):
        flags = os.O_RDONLY | os.O_EXCL | os.O_NOFOLLOW | os.O_DIRECT | os.O_CLOEXEC
        self.fd = os.open(self.path, flags)
        try:
            self.verify()
            self.check_mounts()
            guard(os.path.samestat(destination(self.job.parent, self.node), self.parent), "destination_changed")
            with mmap.mmap(-1, MIB) as self.buffer:
                yield self
        finally:
            os.close(self.fd)

    def read(self, pos, length):
        self.verify()
        try:
            n = os.preadv(self.fd, [memoryview(self.buffer)[:length]], pos)
        finally:
            self.verify()
        guard(n == length, "short_read")
        return self.buffer[:n]


def available(fd):
    info = os.fstatvfs(fd)
    return info.f_bavail * info.f_frsize


def opened(directory, name, flags):
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_dev != os.fstat(directory).st_dev:
        os.close(fd)
        raise Stop("unsafe_output")
    return os.fdopen(fd, "rb" if flags == os.O_RDONLY else "r+b", buffering=0)


@contextmanager
def output(disk, resume):
    import fcntl
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    parent = os.open(disk.job.parent, flags)
    try:
        guard(os.path.samestat(os.fstat(parent), disk.parent), "destination_changed")
        if not resume:
            guard(available(parent) >= disk.size + RESERVE, "space")
            os.mkdir(disk.job.name, 0o700, dir_fd=parent)
        directory = os.open(disk.job.name, flags, dir_fd=parent)
    finally:
        os.close(parent)
    try:
        info = os.fstat(directory)
        guard(info.st_dev == disk.parent.st_dev and info.st_uid == os.geteuid()
              and not info.st_mode & 0o077, "unsafe_job")
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        mode = os.O_RDWR
        if resume:
            f = os.stat("recovered.img", dir_fd=directory, follow_symlinks=False)
            guard(stat.S_ISREG(f.st_mode) and f.st_size == disk.size and f.st_nlink == 1, "wrong_image")
        else:
            mode |= os.O_CREAT | os.O_EXCL
        with opened(directory, "recovered.img", mode) as image:
            if not resume:
                image.truncate(disk.size)
            yield directory, image
    finally:
        os.close(directory)


def checkpoint(key, segments, reason, version="p1-v1"):
    lines = [f"# {version} {key} {reason}\n", "0 + 1\n" if reason == "finished" else "0 ? 1\n"]
    for pos, size, state, checksum in segments:
        lines.append(f"{pos} {size} {state} # {checksum}\n")
    body = "".join(lines).encode("ascii")
    guard(len(body) < RESERVE//2, "map_limit")
    return body + b"# checksum " + digest(body).encode("ascii") + b"\n"


def commit(directory, image, key, segments, reason):
    os.fsync(image.fileno())
    data = checkpoint(key, segments, reason)
    tmp = "checkpoint-" + os.urandom(12).hex()
    with opened(directory, tmp, os.O_CREAT | os.O_EXCL | os.O_RDWR) as stream:
        guard(stream.write(data) == len(data), "map_write")
        os.fsync(stream.fileno())
    os.replace(tmp, "progress.map", src_dir_fd=directory, dst_dir_fd=directory)
    os.fsync(directory)


def load(directory, image, key, disk):
    with opened(directory, "progress.map", os.O_RDONLY) as stream:
        return restore(stream.read(RESERVE), image, key, disk)


def restore(data, image, key, disk, version="p1-v1"):
    body, sep, checksum = data.rpartition(b"# checksum ")
    guard(sep and digest(body).encode() == checksum.strip(), "corrupt_map")
    first, _, *rows = body.decode("ascii").splitlines()
    guard(first.startswith(f"# {version} {key} "), "job_mismatch")
    cursor, result = 0, []
    for line in rows:
        start, length, state, comment, expected = line.split()
        pos, size = int(start), int(length)
        guard(pos == cursor and 0 < size <= disk.size - pos and size % disk.unit == 0
              and state in ("+", "-", "?", "*") and comment == "#", "invalid_range")
        if state == "+":
            h = hashlib.sha256()
            image.seek(pos)
            remaining = size
            while remaining:
                piece = image.read(min(remaining, MIB))
                guard(piece, "truncated_output")
                h.update(piece)
                remaining -= len(piece)
            guard(h.hexdigest() == expected, "output_changed")
        result.append((pos, size, state, expected))
        cursor += size
    guard(cursor == disk.size, "wrong_capacity")
    return result


def append(done, pos, size, state, checksum="-"):
    if done and state != "+" and done[-1][2] == state:
        start, length, _, _ = done[-1]
        guard(start + length == pos, "out_of_order")
        done[-1] = (start, length + size, state, "-")
    else:
        done.append((pos, size, state, checksum))


def copy(disk, image, parts, save, space, stopped, *, refine=False, pause_after=None, meter=None):
    """One bounded sweep or one opt-in subdivision pass. No automatic reconnect."""
    work = deque(parts)
    done = []
    target = "*" if refine else "?"
    attempts = errors = streak = written = 0
    reason = "finished"
    hasher = None
    last = time.monotonic()

    def flush():
        nonlocal hasher
        if hasher is not None:
            append(done, start, written, "+", hasher.hexdigest())
            hasher = None

    while work:
        pos, size, state, sha = work[0]
        if state != target:
            flush()
            append(done, *work.popleft())
            continue
        if stopped() or (pause_after is not None and attempts >= pause_after):
            reason = "paused"
            break
        if space() < RESERVE + min(size, MIB):
            reason = "space"
            break
        n = min(size, MIB)
        attempts += 1
        before = time.monotonic()
        try:
            data = meter.read(disk.read,pos,n) if meter else disk.read(pos,n)
            guard(len(data) == n, "short_read")
        except Stop as exc:
            reason = str(exc)
            break
        except OSError as exc:
            if exc.errno != errno.EIO:
                reason = "source_unavailable"
                break
            errors += 1
            if meter:
                meter.errors = errors
            streak += 1
            flush()
            if streak >= 16 or errors >= 128 or time.monotonic()-before >= 10:
                reason = "error_limit"
                break
            if refine and n > disk.unit:
                half = (n // (2 * disk.unit)) * disk.unit
                work.popleft()
                work.appendleft((pos+half, size-half, state, "-"))
                work.appendleft((pos, half, state, "-"))
                continue
            append(done, pos, n, "-" if refine else "*")
            if meter:
                meter.mark(pos,n,done[-1][2])
        else:
            streak = 0
            started = time.perf_counter()
            image.seek(pos)
            guard(image.write(data) == n, "short_write")
            if hasher is None:
                start, written, hasher = pos, 0, hashlib.sha256()
            if meter:
                meter.cost["write"] += time.perf_counter()-started
                meter.call("hash",hasher.update,data)
                meter.mark(pos,n,"+")
            else:
                hasher.update(data)
            written += n
        work.popleft()
        if n < size:
            work.appendleft((pos+n, size-n, state, "-"))
        if time.monotonic()-before >= 10:
            reason = "slow_read"
            break
        if (hasher and written >= BATCH) or time.monotonic()-last >= 30 or attempts % 2048 == 0:
            flush()
            save(done + list(work), "checkpoint")
            last = time.monotonic()
    flush()
    final = done + list(work)
    if reason == "finished" and any(row[2] != "+" for row in final):
        reason = "partial"
    save(final, reason)
    return dict(status=reason, read_requests=attempts, errors=errors, total_bytes=disk.size,
                finished_bytes=sum(size for _, size, state, _ in final if state == "+"))


def execute(disk, token, safe, *, resume=False, refine=False, pause_after=None, stopped=lambda: False):
    guard(safe and token == disk.token, "review_required")
    guard(not refine or resume, "resume_required")
    guard(pause_after is None or pause_after > 0, "invalid_budget")
    with disk.connect(), output(disk, resume) as (directory, image):
        key = digest(encode([disk.key, identity(image)]))

        def save(rows, reason):
            commit(directory, image, key, rows, reason)

        if resume:
            parts = load(directory, image, key, disk)
            pending = sum(size for _, size, kind, _ in parts if kind in ("?", "*"))
            guard(available(directory) >= pending + RESERVE, "space")
        else:
            parts = [(0, disk.size, "?", "-")]
            save(parts, "created")
        guard(not refine or all(row[2] != "?" for row in parts), "finish_sweep_first")
        return copy(disk, image, parts, save, lambda: available(directory), stopped,
                    refine=refine, pause_after=pause_after)


def main():
    p = Parser(prog="device.py", description=__doc__)
    p.add_argument("action", choices=("inspect", "copy"))
    p.add_argument("source", type=Path)
    p.add_argument("job", type=Path)
    p.add_argument("--confirm")
    p.add_argument("--safe-to-read", action="store_true")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--refine", action="store_true")
    p.add_argument("--pause-after", type=int)
    args = p.parse_args()
    stop = False

    def pause(*_):
        nonlocal stop
        stop = True

    try:
        disk = Disk(args.source, args.job)
        if args.action == "inspect":
            print(json.dumps(dict(bus=disk.bus, capacity=disk.size, logical_sector=disk.unit,
                                  confirm=disk.token, free=shutil.disk_usage(disk.job.parent).free)))
            return 0
        signal.signal(signal.SIGINT, pause)
        signal.signal(signal.SIGTERM, pause)
        result = execute(disk, args.confirm, args.safe_to_read, resume=args.resume, refine=args.refine,
                         pause_after=args.pause_after, stopped=lambda: stop)
        print(json.dumps(result))
        return {"finished": 0, "partial": 1}.get(result["status"], 3)
    except Stop as exc:
        print(json.dumps(dict(stopped=str(exc))), file=sys.stderr)
    except (OSError, ValueError, TypeError, OverflowError):
        print('{"stopped":"check_device_or_destination"}', file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
