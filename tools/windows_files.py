"""Hosted Windows only. Format newly created fixed VHDs, never a supplied device."""
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile

from windows_lab import mounted, storage, expect
from volumes import Volume, u
from files import recover
from windows import ranges, execute
from win_disk import WindowsDisk, win_error

MB = 1 << 20
SIZE = 128*MB
FORMAT = r"""
$path = $env:LAB_CONTAINER
Mount-DiskImage -ImagePath $path -Access ReadWrite -NoDriveLetter | Out-Null
Update-HostStorageCache
$image = Get-DiskImage -ImagePath $path
$d = Get-Disk -Number $image.Number
if (!$image.Attached -or $image.ImagePath -ne $path -or
    $d.CimInstanceProperties['BusType'].Value -ne 15 -or $d.Size -ne 134217728 -or
    $d.PartitionStyle -ne 'RAW' -or $d.IsBoot -or $d.IsSystem) { throw 'Unexpected VHD' }
$initialized = Initialize-Disk -InputObject $d -PartitionStyle MBR -PassThru
$p = New-Partition -DiskNumber $initialized.Number -UseMaximumSize -AssignDriveLetter
if ($p.DiskNumber -ne (Get-DiskImage -ImagePath $path).Number) { throw 'Wrong partition' }
$p | Format-Volume -FileSystem $env:LAB_FS -Confirm:$false -Force | Out-Null
if ((Get-Partition -DriveLetter $p.DriveLetter).DiskNumber -ne $d.Number) { throw 'Wrong volume' }
Write-Output $p.DriveLetter
"""


@contextmanager
def formatted(path, fs):
    expect(not path.exists() and fs in ("NTFS", "FAT32", "exFAT"), "invalid fixture")
    script = path.with_suffix(".txt")
    script.write_text(f'create vdisk file="{path}" maximum=128 type=fixed\n', encoding="ascii")
    subprocess.run(["diskpart.exe", "/s", str(script)], check=True, timeout=60,
                   stdout=subprocess.DEVNULL)
    expect(path.stat().st_size == SIZE+512, "fixed VHD expected")
    try:
        result = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "$ErrorActionPreference='Stop';" + FORMAT], text=True, timeout=90,
            env=dict(os.environ, LAB_CONTAINER=str(path), LAB_FS=fs))
        letter = result.strip().splitlines()[-1]
        expect(len(letter) == 1 and letter in "DEFGHIJKLMNOPQRSTUVWXYZ", "unexpected drive")
        yield Path(letter + ":/")
    finally:
        storage(path, """
        if ((Get-DiskImage -ImagePath $env:TEST_VHD).Attached) {
            Dismount-DiskImage -ImagePath $env:TEST_VHD | Out-Null
        }
        if ((Get-DiskImage -ImagePath $env:TEST_VHD).Attached) { throw 'cleanup' }
        """)


def populate(root):
    rnd = random.Random(824)
    truth = {
        "alpha/shared.bin": rnd.randbytes(258111),
        "beta/shared.bin": rnd.randbytes(310077),
        "alpha/한글 파일.txt": "복구용 합성 문서".encode()*5,
        "alpha/temporary.bin": rnd.randbytes(44001),
        "alpha/damaged.bin": rnd.randbytes(51771),
        "alpha/empty.txt": b"",
        "alpha/slow.bin": rnd.randbytes(66013),
    }
    for folder in ("alpha", "beta"):
        (root / folder).mkdir()
    for name, data in truth.items():
        (root / name).write_bytes(data)
    pieces = []
    for i in range(8):
        piece = rnd.randbytes(128*1024)
        pieces.append(piece)
        with (root / "alpha/split.bin").open("ab") as out:
            out.write(piece)
            out.flush()
            os.fsync(out.fileno())
        (root / f"padding{i}.bin").write_bytes(rnd.randbytes(2*MB))
    truth["alpha/split.bin"] = b"".join(pieces)
    deleted = root / "alpha/deleted.bin"
    deleted.write_bytes(rnd.randbytes(23579))
    deleted.unlink()
    return truth, pieces


def selective(folder, fs, vhd, raw, truth, split):
    selected = [n for n in truth if n not in ("alpha/slow.bin", "beta/shared.bin")]
    temp = raw.index(truth["alpha/temporary.bin"])+4096
    damaged = raw.index(truth["alpha/damaged.bin"])+4096
    slow = raw.index(truth["alpha/slow.bin"])+4096
    holes = [(temp, 4096), (damaged, 8192), (slow, 4096), (split[5]+512, 512)]
    previous = bytearray(raw)
    cursor, intervals = 0, []
    for a, n in sorted(holes):
        expect(a % 512 == 0 and cursor < a, "sector boundaries")
        intervals.extend([[cursor, a, "+"], [a, a+n, "?"]])
        previous[a:a+n] = bytes(n)
        cursor = a+n
    intervals.append([cursor, SIZE, "+"])
    lost = sum(n for a, n in holes)
    table, base = folder / "map.json", folder / "old.img"
    table.write_text(json.dumps(dict(disk_size=SIZE, intervals=intervals,
                         stats=dict(untested_bytes=lost, rescued_bytes=SIZE-lost,
                                    bad_bytes=0, skipped_bytes=0))))
    base.write_bytes(previous)

    def extract(tag, job=None):
        out = folder / tag
        recover(base, out, table=table, targets=selected, patch=job, paired=job is not None,
                verify=True)
        rows = json.loads((out / "index.json").read_text())["files"]
        expect([r["name"] for r in rows] == selected, "selection")
        matches = 0
        for row in rows:
            expected = truth[row["name"]]
            data = (out / row["output"]).read_bytes()
            if row["status"] == "covered":
                expect(data == expected and row["sha256"] == hashlib.sha256(expected).hexdigest(),
                       "false success")
                matches += 1
            else:
                expect(row["status"] == "incomplete", "unresolved")
                expect(data == b"".join(expected[p:p+n] for p,n in row["logical_pieces"]),
                       "partial data mismatch")
        return out, rows, matches

    out, _, before = extract("before")
    expect(before == len(selected)-3, "offline count")
    job = folder / "patch"
    requested = ranges(out / "missing.json", SIZE, 512)
    expect(requested.prefix[-1] == 12800 and not requested.contains(slow), "incorrect scope")
    original = hashlib.sha256(vhd.read_bytes()).digest()
    with mounted(vhd):
        disk = WindowsDisk(job, vhd=vhd)
        read = disk.read
        failed, successful = False, []

        def faults(p, n):
            nonlocal failed
            expect(requested.before(p+n)-requested.before(p) == n, "unrequested sector")
            if p <= temp < p+n and not failed:
                failed = True
                raise win_error(1117)
            if p <= damaged+1536 < p+n:
                raise win_error(23)
            successful.append((p,n))
            return read(p,n)

        disk.read = faults
        first = execute(disk, disk.token, True, wanted=requested)
        expect(first["errors"] == 2 and first["new_source_bytes"] == 512, "sweep")
        _, _, swept = extract("sweep", job)
        expect(swept == before+1, "split recovery")
        result = execute(disk, disk.token, True, wanted=requested, resume=True, refine=True)
        expect(result["selected_pending"] == 512, "bad sector")
    _, rows, after = extract("after", job)
    expect(sum(n for p,n in successful) == 12288 and after == len(selected)-1, "recovery")
    partial = [r for r in rows if r["status"] == "incomplete"]
    expect(len(partial) == 1 and partial[0]["name"] == "alpha/damaged.bin"
           and partial[0]["missing_bytes"] == 512, "unmarked loss")
    expect(base.read_bytes() == previous and hashlib.sha256(vhd.read_bytes()).digest() == original,
           "source mutated")
    print(fs, "selected", len(selected), "exact before/sweep/refine", before, swept, after,
          "requested unique 12800, recovered 12288, missing 512, false successes 0")


def run(folder, fs):
    vhd = folder / "sample.vhd"
    with formatted(vhd, fs) as root:
        truth, pieces = populate(root)
    raw = vhd.read_bytes()[:SIZE]
    where = [raw.index(piece) for piece in pieces]
    breaks = sum(b != a+len(pieces[0]) for a, b in zip(where, where[1:]))
    print(fs, "Windows format OK, discontinuities:", breaks, "payloads:", len(truth))
    class Check:
        size = SIZE

        def read(self, a, n):
            return raw[a:a+n]

    volume = Volume(Check(), u(raw, 454)*512, u(raw, 458)*512)
    entries = volume.scan()
    expect(volume.fs == fs and breaks == 7, "expected FS and split file")
    found = {e.name:e for e in entries if not e.deleted}
    print("Catalog targets found:", len(set(truth) & found.keys()), "skipped:", volume.skipped)
    for name, expected in truth.items():
        entry = found[name]
        data = entry.inline if entry.inline is not None else b"".join(raw[a:a+n] for a,n in entry.runs)
        expect(data == expected, "file mismatch")
    selective(folder, fs, vhd, raw, truth, where)


if __name__ == "__main__":
    expect(os.environ.get("GITHUB_ACTIONS") == "true" and
           os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and
           os.environ.get("RUNNER_OS") == "Windows", "hosted Windows only")
    for fs in ("NTFS", "FAT32", "exFAT"):
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp).resolve(), fs)
        expect(not Path(tmp).exists(), "cleanup failed")
        print(fs, "detached, temporary files removed")
