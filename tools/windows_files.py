"""Hosted Windows only. Format newly created fixed VHDs, never a supplied device."""
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import random
import struct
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


def compound():
    """Minimal synthetic HWP stream layout for structural checks only."""
    end, free = 0xfffffffe, 0xffffffff
    header = bytearray(512)
    header[:8] = bytes.fromhex("d0cf11e0a1b11ae1")
    struct.pack_into("<5H", header, 24, 62, 3, 0xfffe, 9, 6)
    struct.pack_into("<9I", header, 40, 0, 1, 1, 0, 4096, end, 0, end, 0)
    struct.pack_into("<109I", header, 76, 0, *([free]*108))
    fat = [0xfffffffd, 2, end]
    for start in (3, 11, 19):
        fat.extend([*range(start+1, start+8), end])
    directory = bytearray(1024)

    def record(i, name, kind, start=end, size=0, left=free, right=free, child=free):
        label = (name+"\0").encode("utf-16le")
        off = i*128
        directory[off:off+len(label)] = label
        struct.pack_into("<HBBIII", directory, off+64, len(label), kind, 1, left, right, child)
        struct.pack_into("<IQ", directory, off+116, start, size)

    record(0, "Root Entry", 5, child=2)
    record(1, "DocInfo", 2, 11, 4096)
    record(2, "BodyText", 1, left=1, right=3, child=4)
    record(3, "FileHeader", 2, 3, 4096)
    record(4, "Section0", 2, 19, 4096)
    return bytes(header + struct.pack("<128I", *fat, *([free]*(128-len(fat)))) + directory
                 + b"HWP Document File".ljust(4096, b"\0") + bytes(8192))


def media():
    from PIL import Image
    from pypdf import PdfWriter
    import av
    jpeg, pdf, mp4 = io.BytesIO(), io.BytesIO(), io.BytesIO()
    Image.new("RGB", (64, 64), (20, 45, 200)).save(jpeg, format="JPEG")
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=200)
    writer.write(pdf)
    with av.open(mp4, mode="w", format="mp4") as container:
        stream = container.add_stream("mpeg4", rate=8)
        stream.codec_context.width = stream.codec_context.height = 64
        stream.codec_context.pix_fmt = "yuv420p"
        for i in range(12):
            frame = av.VideoFrame(64, 64, "yuv420p")
            for plane in frame.planes:
                plane.update(bytes([20+i*10])*plane.buffer_size)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return {"alpha/photo.txt":jpeg.getvalue(), "alpha/doc.pdf":pdf.getvalue(),
            "alpha/movie.mp4":mp4.getvalue(), "alpha/layout.hwp":compound()}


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
    truth.update(media())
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
    (root / "batch").mkdir()
    for i in range(100):
        (root / f"batch/item{i:03}.bin").write_bytes(rnd.randbytes(16000+i*13))
    recycle = root / "$Recycle.Bin" / "sample"
    recycle.mkdir(parents=True, exist_ok=True)
    hint = "old/folder/report.pdf\0".encode("utf-16le")
    payload = truth["alpha/doc.pdf"]
    (recycle / "$RABC123.pdf").write_bytes(payload)
    (recycle / "$IABC123.pdf").write_bytes(struct.pack("<QQQI", 2, len(payload), 0, len(hint)//2)+hint)
    deleted = root / "alpha/deleted.bin"
    removed = rnd.randbytes(23579)
    with deleted.open("xb") as f:
        f.write(removed)
        f.flush()
        os.fsync(f.fileno())
    record_id = deleted.stat().st_ino & ((1 << 48)-1)
    deleted.unlink()
    return truth, pieces, removed, record_id, (root/"alpha/slow.bin").stat().st_ino & ((1 << 48)-1)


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
        hashes = {name:hashlib.sha256(truth[name]).hexdigest() for name in selected}
        report = recover(base, out, table=table, targets=selected, patch=job, paired=job is not None,
                         verify=True, hashes=hashes)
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
        expect(report["hash_counts"] == {"match":matches}, "trusted hash mismatch")
        return out, rows, matches

    out, _, before = extract("before")
    recycled = folder / "recycle"
    recover(base, recycled, table=table, targets=["$Recycle.Bin/sample/$RABC123.pdf"])
    hint = json.loads((recycled / "index.json").read_text())["files"][0]
    expect(hint.get("recycle_name_hint") == "old/folder/report.pdf", "recycle match")
    expect((recycled / hint["output"]).read_bytes() == truth["alpha/doc.pdf"], "recycle bytes")
    print(fs, "synthetic recycle pair matched")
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
    checks = {r["name"]:r.get("format") for r in rows}
    for name, status in (("photo.txt","decoded"), ("movie.mp4","video_decoded"),
                         ("doc.pdf","structure"), ("layout.hwp","structure")):
        expect(checks["alpha/"+name]["check"] == status, "format check: "+str(checks["alpha/"+name]))
    expect(checks["alpha/photo.txt"]["extension_matches"] is False, "mislabeled JPEG")
    print(fs, "JPEG and video decoded, PDF and synthetic HWP layout checked")
    expect(sum(n for p,n in successful) == 12288 and after == len(selected)-1, "recovery")
    partial = [r for r in rows if r["status"] == "incomplete"]
    expect(len(partial) == 1 and partial[0]["name"] == "alpha/damaged.bin"
           and partial[0]["missing_bytes"] == 512, "unmarked loss")
    expect(base.read_bytes() == previous and hashlib.sha256(vhd.read_bytes()).digest() == original,
           "source mutated")
    print(fs, "selected", len(selected), "exact before/sweep/refine", before, swept, after,
          "requested unique 12800, recovered 12288, missing 512, false successes 0")


def batch(folder, fs, vhd, raw):
    """Use known payload bytes as an independent oracle, without consulting the parser."""
    rnd = random.Random(824)
    for n in (258111, 310077, 44001, 51771, 66013):
        rnd.randbytes(n)
    for _ in range(8):
        rnd.randbytes(128*1024)
        rnd.randbytes(2*MB)
    truth = {f"batch/item{i:03}.bin":rnd.randbytes(16000+i*13) for i in range(100)}
    selected = list(truth)[:80]
    previous = bytearray(raw)
    holes, transient, permanent = [], set(), set()
    for i, data in enumerate(truth.values()):
        if i < 32:
            continue
        p = raw.index(data)+4096
        holes.append(p)
        previous[p:p+4096] = bytes(4096)
        if i < 80 and i % 6 in (0, 2):
            transient.add(p)
        if i < 80 and i % 6 == 4:
            permanent.add(p+512)
    cursor, lines = 0, ["0 ? 1"]
    for a in sorted(holes):
        lines.extend([f"{cursor} {a-cursor} +", f"{a} 4096 ?"])
        cursor = a+4096
    lines.append(f"{cursor} {SIZE-cursor} +")
    table, base = folder/"batch.map", folder/"batch.img"
    table.write_text("\n".join(lines)+"\n")
    base.write_bytes(previous)
    job = folder/"batch-job"

    def check_files(tag, patch=None):
        out = folder/tag
        recover(base, out, table=table, targets=selected, patch=patch, paired=patch is not None)
        rows = json.loads((out/"index.json").read_text())["files"]
        expect([r["name"] for r in rows] == selected, "batch selection")
        ok = 0
        for r in rows:
            data = (out/r["output"]).read_bytes()
            original = truth[r["name"]]
            if r["status"] == "covered":
                expect(original == data, "incorrect full file")
                ok += 1
            else:
                expect(data == b"".join(original[p:p+n] for p,n in r["logical_pieces"]),
                       "incorrect fragments")
        return ok

    expect(check_files("batch-start") == 32, "batch baseline")
    scope = ranges(folder/"batch-start"/"missing.json", SIZE, 512)
    expect(scope.prefix[-1] == 48*4096 and all(not scope.contains(p) for p in holes[48:]),
           "other files selected")
    requested = 0
    original_hash = hashlib.sha256(vhd.read_bytes()).digest()
    with mounted(vhd):
        disk = WindowsDisk(job, vhd=vhd)
        read = disk.read

        def fault(p, n):
            nonlocal requested
            requested += n
            expect(scope.before(p+n)-scope.before(p) == n, "outside selection")
            if p in transient:
                transient.remove(p)
                raise win_error(1117)
            if any(p <= a < p+n for a in permanent):
                raise win_error(23)
            return read(p,n)

        disk.read = fault
        r = execute(disk, disk.token, True, wanted=scope)
        expect(r["errors"] == 24 and check_files("batch-pass", job) == 56, "batch sweep")
        r = execute(disk, disk.token, True, wanted=scope, resume=True, refine=True)
        expect(r["selected_pending"] == 8*512 and check_files("batch-final", job) == 72,
               "batch final")
    expect(original_hash == hashlib.sha256(vhd.read_bytes()).digest() and
           base.read_bytes() == previous, "batch mutation")
    print(fs, "batch 80/100 selected, exact 32 -> 56 -> 72, partial 8, unselected reads 0,",
          "unique scope 196608, requested including retries", requested)


def run(folder, fs):
    vhd = folder / "sample.vhd"
    with formatted(vhd, fs) as root:
        truth, pieces, removed, record_id, retained_id = populate(root)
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
    expect(not any(e.name == "alpha/deleted.bin" and not e.deleted for e in entries),
           "deleted listed as live")
    if fs == "NTFS":
        from volumes import subset
        first = volume.read(u(volume.boot, 48, 8)*volume.cluster, 1024)
        layout = volume.record(first, 0)[3][1]
        sample = folder/"deleted.img"
        sample.write_bytes(raw)
        before = folder/"real-delete"
        recover(sample, before, complete=True, deleted=True, targets=["alpha/deleted.bin"])
        actual = json.loads((before/"index.json").read_text())["files"][0]
        expect(actual["status"] != "covered" and not (before/"missing.json").exists(),
               "deleted reported as live")
        exact = "output" in actual and (before/actual["output"]).read_bytes() == removed
        print("NTFS Windows deletion:", actual["status"], "payload exact:", exact)
        # Independent positive control. Clear only the in-use bit on a disposable
        # offline copy of a known intact record, never the mounted VHD.
        pos = next(subset(layout, retained_id*1024+22, 2))[0]+volume.offset
        with sample.open("r+b") as f:
            f.seek(pos)
            flags = f.read(2)
            expect(flags[0] & 1, "expected active record")
            f.seek(pos)
            f.write(bytes([flags[0] & 254]))
        after = folder/"retained"
        recover(sample, after, complete=True, deleted=True, targets=["alpha/slow.bin"])
        row = json.loads((after/"index.json").read_text())["files"][0]
        expect(row["status"] == "candidate" and
               (after/row["output"]).read_bytes() == truth["alpha/slow.bin"], "retained record")
        print("NTFS simulated inactive record with intact runs: candidate bytes match")
    expect(volume.fs == fs and breaks == 7, "expected FS and split file")
    found = {e.name:e for e in entries if not e.deleted}
    print("Catalog targets found:", len(set(truth) & found.keys()), "skipped:", volume.skipped)
    for name, expected in truth.items():
        entry = found[name]
        data = entry.inline if entry.inline is not None else b"".join(raw[a:a+n] for a,n in entry.runs)
        expect(data == expected, "file mismatch")
    selective(folder, fs, vhd, raw, truth, where)
    batch(folder, fs, vhd, raw)


if __name__ == "__main__":
    expect(os.environ.get("GITHUB_ACTIONS") == "true" and
           os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and
           os.environ.get("RUNNER_OS") == "Windows", "hosted Windows only")
    for fs in ("NTFS", "FAT32", "exFAT"):
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp).resolve(), fs)
        expect(not Path(tmp).exists(), "cleanup failed")
        print(fs, "detached, temporary files removed")
