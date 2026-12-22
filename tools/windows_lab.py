"""Ephemeral, synthetic Windows runner test. No user device arguments."""
from contextlib import contextmanager
import os
import json
import time
import ctypes
from pathlib import Path
import subprocess
import struct
import tempfile

from recovery_lab import expect, make_volume
from win_disk import WindowsDisk, win_error
from windows import Spans, execute, Stop, offline
from triage import read_map


def storage(path, script):
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'; " + script],
                   env=dict(os.environ, TEST_VHD=str(path)), check=True, timeout=60)


@contextmanager
def mounted(path):
    try:
        storage(path, """
        Mount-DiskImage -ImagePath $env:TEST_VHD -Access ReadOnly -NoDriveLetter | Out-Null
        Update-HostStorageCache
        """)
        yield
    finally:
        storage(path, """
        if ((Get-DiskImage -ImagePath $env:TEST_VHD).Attached) {
            Dismount-DiskImage -ImagePath $env:TEST_VHD | Out-Null
        }
        if ((Get-DiskImage -ImagePath $env:TEST_VHD).Attached) { throw 'still attached' }
        """)


def interrupted(folder, vhd, truth, files, whole):
    mb = 1 << 20
    base, table = folder / "old.img", folder / "old.json"
    previous = truth[:2*mb] + b"?"*(len(truth)-2*mb)
    base.write_bytes(previous)
    table.write_text(json.dumps(dict(
        disk_size=len(truth), intervals=[[0, 2*mb, "+"], [2*mb, len(truth), "?"]],
        stats=dict(rescued_bytes=2*mb, skipped_bytes=0, bad_bytes=0,
                   untested_bytes=len(truth)-2*mb))))
    legacy = dict(base=base, legacy_map=table, accept=True)
    job = folder / "selective"
    image = job / "recovered.img"
    selected = [files[i] for i in (0, 2, 3)]
    offsets = [mb+sector*512 for _, sectors, _ in selected for sector in sectors]
    wanted = Spans([(p, p+512) for p in offsets])
    slow = Spans([(offsets[-2], offsets[-1]+512)])
    targets = folder / "targets.json"
    targets.write_text(json.dumps([[[p, 512]] for p in offsets]))
    estimate = offline(base, table, 512, targets, None)
    expect(estimate["provisional_bytes"] == 512 and estimate["unconfirmed_bytes"] == 3072,
           "offline estimate")

    def verify_files(count):
        with image.open("rb") as f:
            for _, sectors, contents in selected[:count]:
                parts = []
                for sector in sectors:
                    f.seek(mb+sector*512)
                    parts.append(f.read(512))
                expect(b"".join(parts)[:len(contents)] == contents, "priority file")

    with mounted(vhd):
        disk = WindowsDisk(job, vhd=vhd)
        read = disk.read
        requests = []

        def recorded(pos, n):
            requests.append((pos, n))
            return read(pos, n)

        disk.read = recorded
        r = execute(disk, disk.token, True, wanted=wanted, avoid=slow, **legacy)
        expect(r["selected_pending"] == 0 and r["avoided_bytes"] == 1024, "avoid")
        expect(requests == [(offsets[1], 1024), (offsets[3], 1024)], "extent selection")
        expect(r["provisional_bytes"] == 512, "inherited count")
        verify_files(2)
        print("Priority: 2 files match, 512 inherited, 2048 fresh, 1024 deferred")

        def delayed(pos, n):
            time.sleep(1.1)
            return read(pos, n)

        disk.read = delayed
        r = execute(disk, disk.token, True, wanted=whole, resume=True, seconds=1, **legacy)
        expect(r["status"] == "paused" and r["source_requests"] == 1, "slow pause")
        print("Budget: paused after one delayed source request")
        disk.read = read

        def detach(pos, n):
            storage(vhd, "Dismount-DiskImage -ImagePath $env:TEST_VHD | Out-Null")
            return read(pos, n)

        disk.read = detach
        r = execute(disk, disk.token, True, wanted=whole, resume=True, **legacy)
        expect(r["new_source_bytes"] == 0 and r["status"] in
               ("device_control_failed", "device_changed", "disconnected", "seek_failed",
                "source_unavailable", "short_read"), "lost VHD")
        print("Detached VHD with handle open: stopped, zero new bytes")

    other = folder / "different.vhd"
    other.write_bytes(vhd.read_bytes())
    with mounted(other):
        wrong = WindowsDisk(job, vhd=other)
        try:
            execute(wrong, wrong.token, True, wanted=whole, resume=True, **legacy)
        except Stop as exc:
            expect(str(exc) == "job_mismatch", "expected identity rejection")
        else:
            raise AssertionError("replacement accepted")
        print("Same-capacity replacement VHD rejected")

    with mounted(vhd):
        disk = WindowsDisk(job, vhd=vhd)
        read = disk.read
        bad = 6*mb + 512
        transient = 4*mb + 512
        failed_once = False

        def injected(pos, n):
            nonlocal failed_once
            expect(pos >= 3*mb, "reread after reattach")
            if pos <= bad < pos+n:
                raise win_error(23)
            if pos <= transient < pos+n and not failed_once:
                failed_once = True
                raise win_error(1117)
            return read(pos, n)

        disk.read = injected
        r = execute(disk, disk.token, True, wanted=whole, resume=True, **legacy)
        expect(r["errors"] == 2 and r["selected_pending"] == 2*mb, "sweep errors")
        verify_files(3)
        print("Reattached: three priority files match, two 1 MiB reads deferred")
        r = execute(disk, disk.token, True, wanted=whole, resume=True, refine=True, **legacy)
        expect(r["status"] == "partial" and r["selected_pending"] == 512, "isolation")
        expect(r["provisional_bytes"] == 2*mb, "provenance")
        summary = read_map(job / "progress.map", targets)
        expect(summary["provisional_bytes"] == 2*mb and summary["targets"]["covered"] == 7,
               "provenance in offline report")
        recovered = image.read_bytes()
        expect(recovered[:bad] == truth[:bad] and recovered[bad+512:] == truth[bad+512:],
               "wrong recovered bytes")
        expect(recovered[bad:bad+512] == bytes(512) != truth[bad:bad+512], "incorrect hole")
        print("Injected transient + persistent errors: 33553920 matching, 512 missing, 2097152 provisional")
    expect(base.read_bytes() == previous, "prior image changed")


def large_offsets(folder):
    """Read only two sectors of a large, empty, dynamically allocated VHD."""
    vhd = folder / "large.vhd"
    script = folder / "expandable.txt"
    script.write_text(f'create vdisk file="{vhd}" maximum=1048576 type=expandable\n', encoding="ascii")
    subprocess.run(["diskpart.exe", "/s", str(script)], check=True, timeout=60)
    original = vhd.read_bytes()
    with mounted(vhd):
        disk = WindowsDisk(folder / "large-job", vhd=vhd)
        size = 1 << 40
        expect(disk.size == size, "large capacity")
        spans = Spans([(0, 512), (size-512, size)])
        result = execute(disk, disk.token, True, wanted=spans)
        expect(result["status"] == "partial" and result["new_source_bytes"] == 1024,
               "sparse zeros counted as finished")
        out = disk.job / "recovered.img"
        expect(out.stat().st_size == size and out.stat().st_file_attributes & 0x200, "sparse output")
        high = ctypes.c_uint32()
        allocated = ctypes.windll.kernel32.GetCompressedFileSizeW(str(out), ctypes.byref(high))
        expect(high.value == 0 and 0 < allocated < 1 << 20, "unexpected NTFS allocation")
        print("Sparse output allocation in bytes:", allocated)
        with out.open("rb") as image:
            image.seek(size-512)
            expect(image.read(512) == bytes(512), "last sector")
        result = execute(disk, disk.token, True, wanted=spans, resume=True)
        expect(result["read_requests"] == 0 and result["selected_pending"] == 0, "repeat selection")
    expect(vhd.read_bytes() == original, "large VHD changed")
    print("1 TiB dynamic VHD: first and last sector only, 1024 bytes counted, no repeat reads")


def run(folder):
    volume, files = make_volume(folder / "truth.raw")
    raw = bytearray(32 << 20)
    struct.pack_into("<I", raw, 440, 0x12635478)
    struct.pack_into("<B3sB3sII", raw, 446, 0, bytes(3), 0x0e, bytes(3), 2048, len(volume)//512)
    raw[510:512] = b"\x55\xaa"
    raw[1 << 20:(1 << 20)+len(volume)] = volume
    struct.pack_into("<I", raw, (1 << 20)+28, 2048)
    truth = bytes(raw)
    vhd = folder / "synthetic.vhd"
    # Create only a new fixed container. No select, format or partition commands.
    script = folder / "create.txt"
    script.write_text(f'create vdisk file="{vhd}" maximum=32 type=fixed\n', encoding="ascii")
    subprocess.run(["diskpart.exe", "/s", str(script)], check=True, timeout=60)
    expect(vhd.stat().st_size == len(truth)+512, "VHD size")
    with vhd.open("r+b") as stream:
        stream.write(truth)
    original = vhd.read_bytes()
    with mounted(vhd):
        disk = WindowsDisk(folder / "job", vhd=vhd)
        with disk.connect():
            expect(disk.read(0, 512) == truth[:512], "boot sector")
            expect(disk.read(len(truth)-512, 512) == truth[-512:], "final sector")
        print("Windows raw VHD: first and final sectors match")
        whole = Spans([(0, len(truth))])
        result = execute(disk, disk.token, True, wanted=whole)
        expect(result["status"] == "finished", "clean acquisition")
        expect((disk.job / "recovered.img").read_bytes() == truth, "clean bytes")
        print("Clean 32 MiB Windows image matches every sector")
    interrupted(folder, vhd, truth, files, whole)
    expect(vhd.read_bytes() == original, "VHD changed")
    large_offsets(folder)


if __name__ == "__main__":
    expect(os.environ.get("GITHUB_ACTIONS") == "true" and
           os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and
           os.environ.get("RUNNER_OS") == "Windows", "hosted Windows only")
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp).resolve())
    expect(not Path(tmp).exists(), "cleanup failed")
    print("VHD detached, unchanged; temporary directory removed")
