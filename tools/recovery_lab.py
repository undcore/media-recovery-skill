"""Build a synthetic FAT16 volume and compare every output sector to ground truth."""
import argparse
import hashlib
import json
from pathlib import Path
import random
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".agents/skills/media-recovery/scripts"))
import rescue
import triage

B = 512
N = 32768
DATA = 289  # reserved boot sector, two 128-sector FATs, 32 root directory sectors
PERMANENT = [[0, 4], [8192, 64], [20000, 128], [N - 1, 1]]
TEMPORARY = [[512, 2], [16384, 3], [30000, 2]]
MIXED = dict(permanent=PERMANENT, transient=TEMPORARY, delay_ms=[[4096, 5]])
SCENARIOS = (
    ("clean", {}, 2),
    ("first-sector", {"permanent": [[0, 1]]}, 2),
    ("burst", {"permanent": [[8192, 64]]}, 2),
    ("transient", {"transient": TEMPORARY}, 2),
    ("mixed-no-retry", MIXED, 0),
    ("mixed", MIXED, 2),
    ("disconnect", dict(MIXED, disconnect_after=83), 2),
)


def expect(ok, message):
    if not ok:
        raise AssertionError(message)


def make_volume(path):
    """A 16 MiB FAT16 superfloppy with four files, one in two extents."""
    rnd = random.Random(202)
    volume = bytearray(N * B)
    volume[DATA*B:] = rnd.randbytes((N-DATA)*B)
    volume[:11] = b"\xeb\x3c\x90LABFAT16"
    struct.pack_into("<HBHBHHBHHHII", volume, 11, B, 1, 1, 2, 512, N, 248, 128, 32, 64, 0, 0)
    struct.pack_into("<BBBI11s8s", volume, 36, 128, 0, 41, 42, b"NO NAME    ", b"FAT16   ")
    volume[510:512] = b"\x55\xaa"
    fat = bytearray(128*B)
    struct.pack_into("<HH", fat, 0, 0xfff8, 0xffff)
    pixels = rnd.randbytes(64 * 64 * 3)
    bmp = struct.pack("<2sIHHI", b"BM", len(pixels)+54, 0, 0, 54)
    bmp += struct.pack("<IiiHHIIiiII", 40, 64, 64, 1, 24, 0, len(pixels), 0, 0, 0, 0)
    files = [
        (b"NOTES   TXT", [512], b"Known text for offline verification.\r\n" * 8),
        (b"PHOTO   BMP", list(range(8192, 8217)), bmp + pixels),
        (b"SPLIT   BIN", [16384, 16385, 24000, 24001], rnd.randbytes(2001)),
        (b"LATE    TXT", [30000, 30001], b"Near the end of the disk.\r\n" * 30),
    ]
    for index, (name, lbas, data) in enumerate(files):
        expect((len(data)+B-1)//B == len(lbas), "invalid fixture allocation")
        clusters = [lba - DATA + 2 for lba in lbas]
        for i, lba in enumerate(lbas):
            nxt = clusters[i+1] if i+1 < len(clusters) else 0xffff
            struct.pack_into("<H", fat, clusters[i]*2, nxt)
            piece = data[i*B:(i+1)*B]
            volume[lba*B:lba*B+len(piece)] = piece
        struct.pack_into("<11sB10xHHHI", volume, 257*B+index*32,
                         name, 32, 0, 33, clusters[0], len(data))
    volume[B:257*B] = fat * 2
    with path.open("xb") as out:
        out.write(volume)
    return bytes(volume), files


def mask_from_map(path):
    rows = [line for line in path.read_text("ascii").splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    mask = []
    for line in rows[1:]:
        pos, length, code = line.split()[:3]
        length = int(length, 0)
        expect(int(pos, 0) == len(mask)*B and length % B == 0, "map discontinuity")
        mask.extend([code == "+"] * (length//B))
    expect(len(mask) == N, f"expected {N} mapped sectors, got {len(mask)}")
    return mask


def inspect(truth, files, image, progress, permanent):
    # Independent byte oracle. A zero-filled hole can coincidentally match the source.
    mask = mask_from_map(progress)
    raw = image.read_bytes()
    expect(len(raw) == len(truth), "wrong image size")
    bad = {i for start, length in permanent for i in range(start, start+length)}
    wrong = 0
    for i, copied in enumerate(mask):
        if copied:
            a = slice(i*B, (i+1)*B)
            wrong += int(i in bad or truth[a] != raw[a])
    intact = 0
    for _, lbas, data in files:
        payload = b"".join(raw[lba*B:(lba+1)*B] for lba in lbas)[:len(data)]
        intact += int(all(mask[lba] for lba in lbas) and payload == data)
    total = sum(mask)
    expect(triage.read_map(progress)["states_bytes"]["finished"] == total*B, "triage mismatch")
    expect(wrong == 0, "falsely completed sector")
    return dict(finished=total, missing=N-total, percent=round(total*100/N, 5),
                available_missed=N-len(bad)-total, false_success=wrong,
                payloads=intact, boot_covered=mask[0])


def reference(folder, source, truth, files):
    """Independent GNU ddrescue baseline for permanent faults only."""
    rows = ["0 + 1"]
    cursor = 0
    for start, count in PERMANENT:
        if start > cursor:
            rows.append(f"{cursor*B} {(start-cursor)*B} +")
        rows.append(f"{start*B} {count*B} -")
        cursor = start + count
    if cursor < N:
        rows.append(f"{cursor*B} {(N-cursor)*B} +")
    else:
        # Test mode caps input at the end of the last readable extent.
        # A sentinel in the test mask only keeps the final bad sector in
        # scope. Both the real input length and --size still stop at N.
        rows.append(f"{N*B} {B} +")
    faults = folder / "mask.map"
    faults.write_text("\n".join(rows) + "\n", encoding="ascii")
    out, progress = folder / "gnu.img", folder / "gnu.map"
    subprocess.run(["ddrescue", "--quiet", "--test-mode="+str(faults),
                    f"--size={N*B}", f"--extend-outfile={N*B}",
                    str(source), str(out), str(progress)], check=True, timeout=120)
    return inspect(truth, files, out, progress, PERMANENT)


def selected_reference(folder, source, truth):
    from project import Project
    from windows import range_groups, Spans, plan as split_plan
    import adaptive, io, errno
    from types import SimpleNamespace
    # One held photo sector, one additional photo gap and a fragmented binary.
    table = folder/"trial.map"
    gaps = [8192,8193,16384,16385,24000,24001]
    previous = bytearray(truth)
    cursor = 0
    with table.open("w") as f:
        f.write("0 ? 1\n")
        for p in gaps:
            if p>cursor:
                f.write(f"{cursor*B} {(p-cursor)*B} +\n")
            f.write(f"{p*B} {B} {'-' if p==8192 else '?'}\n")
            previous[p*B:(p+1)*B] = bytes(B)
            cursor = p+1
        f.write(f"{cursor*B} {(N-cursor)*B} +\n")
    base = folder/"base.img"
    base.write_bytes(previous)
    project = Project(dict(image=str(base),table=str(table)))
    names = ["PHOTO.BMP","SPLIT.BIN"]
    review = project.preview(names,True)
    expect(project.preview(names).report["summary"]["sweep_bytes"]==5*B,"ordinary scope")
    plan = folder/"plan"
    project.save(plan,names,review)
    domain = plan/"domain-sweep.map"
    expected = set(gaps[2:])
    expect({i for i,b in enumerate(mask_from_map(domain)) if b}==expected,"domain")
    bad = 24000
    mask = folder/"bad.map"
    mask.write_text(f"0 + 1\n0 {bad*B} +\n{bad*B} {B} -\n{(bad+1)*B} {(N-bad-1)*B} +\n")
    out,log = folder/"selected.img",folder/"selected.map"
    with out.open("xb") as fresh:
        fresh.truncate(N*B)
    subprocess.run(["ddrescue","--quiet","-c1","-i0","-o0","--test-mode="+str(mask),"-m",str(domain),
                    "--extend-outfile="+str(N*B),str(source),str(out),str(log)],check=True,timeout=40)
    gnu = out.read_bytes()
    # Confirm successful coverage independently, even if a valid sector is all zeros.
    copied = set()
    for line in log.read_text().splitlines():
        fields = line.partition("#")[0].split()
        if len(fields)==3 and fields[2]=="+":
            p,n = (int(x,0) for x in fields[:2])
            expect(p%B==n%B==0,"unaligned GNU map")
            copied.update(range(p//B,(p+n)//B))
    expect(copied==expected-{bad},"GNU progress mismatch")
    # One change at a time from the original unpinned run. Never use personal images.
    for label,flags in (("default",[]),("sector",["-c1"]),("offsets",["-i0","-o0"]),
                        ("presized",[]),("retry",["-r1"])):
        alt = folder/(label+".img")
        if label=="presized":
            with alt.open("xb") as f:
                f.truncate(N*B)
        subprocess.run(["ddrescue","--quiet","--test-mode="+str(mask),"-m",str(domain),
                        "--extend-outfile="+str(N*B),*flags,str(source),str(alt),
                        str(folder/(label+".map"))],check=True,timeout=40)
        other = alt.read_bytes()
        print("GNU diagnostic",label,"equal",other==gnu,"different selected LBAs",
              [i for i in sorted(expected) if other[i*B:(i+1)*B]!=gnu[i*B:(i+1)*B]])
    wanted = range_groups(review.plan["plan"]["sweep"],N*B,B)
    def read(p,n):
        expect(set(range(p//B,(p+n)//B))<=expected,"off domain")
        if p<=bad*B<p+n:
            raise OSError(errno.EIO,"fault")
        return truth[p:p+n]
    disk = SimpleNamespace(size=N*B,unit=B,read=read)
    image = io.BytesIO(bytes(N*B))
    rows,_ = split_plan([(0,N*B,"?","-")],wanted,Spans([]),Spans([]))
    def save(result,reason):
        rows[:] = result
    for refine in [False,True]:
        adaptive.copy(disk,image,rows,save,lambda:1<<30,lambda:False,
                      refine=refine,groups=wanted.groups)
    oracle = bytearray(N*B)
    for i in expected-{bad}:
        oracle[i*B:(i+1)*B] = truth[i*B:(i+1)*B]
    for label,actual in (("adaptive",image.getvalue()),("ddrescue",gnu)):
        if actual!=oracle:
            print(label,len(actual),"mismatched LBAs",
                  [i for i in range(N) if actual[i*B:(i+1)*B]!=oracle[i*B:(i+1)*B]][:12])
            print([line for line in log.read_text().splitlines() if not line.startswith("#")][:14])
            raise AssertionError("selected bytes differ")
    print("GNU ddrescue and adaptive matched: 4 selected, 3 recovered, 1 fault, outside unchanged")


def benchmark(folder, gnu=False):
    source = folder / "source.img"
    truth, files = make_volume(source)
    (folder / "mixed.json").write_text(json.dumps(MIXED), encoding="ascii")
    results = {}
    for name, profile, retries in SCENARIOS:
        job = folder / name
        report = rescue.run(source, job, profile=profile, retries=retries)
        if name == "disconnect":
            expect(report["status"] == "source_unavailable", "disconnect not detected")
            report = rescue.run(source, job, profile=profile, retries=retries, resume=True)
        metrics = inspect(truth, files, job / "recovered.img", job / "progress.map",
                          profile.get("permanent", []))
        expect(report["finished"] == metrics["finished"] and not report["pending"], "unfinished job")
        expect(metrics["available_missed"] == (3 if name == "mixed-no-retry" else 0),
               "unexpected loss of readable sectors")
        expected_files = {"clean": 4, "first-sector": 4, "transient": 4, "mixed-no-retry": 0}
        expect(metrics["payloads"] == expected_files.get(name, 3), "wrong intact payload count")
        expect(report["delay_events"] == int("delay_ms" in profile), "wrong delay count")
        results[name] = dict(metrics, attempts=report["attempts"], delays=report["delay_events"])
    expect(results["disconnect"] == results["mixed"], "resume changed outcome")
    expect((folder / "mixed/recovered.img").read_bytes() ==
           (folder / "disconnect/recovered.img").read_bytes(), "resume changed bytes")
    if gnu:
        # Check fixture layout with an external FAT implementation.
        for name, _, expected in files:
            filename = name[:8].decode().rstrip() + "." + name[8:].decode()
            extracted = subprocess.check_output(["mtype", "-i", str(source), "::"+filename], timeout=30)
            expect(extracted == expected, "FAT payload differs from expected bytes")
        selected_reference(folder,source,truth)
        results["gnu-permanent"] = reference(folder, source, truth, files)
        expect(results["gnu-permanent"]["available_missed"] == 0, "GNU baseline incomplete")
        expect(mask_from_map(folder / "gnu.map") == mask_from_map(folder / "mixed/progress.map"),
               "coverage differs from GNU baseline")
    expect(source.read_bytes() == truth, "input changed")
    print(json.dumps(dict(sectors=N, sector_bytes=B, files=len(files),
                          source_sha256=hashlib.sha256(truth).hexdigest(), results=results), indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", type=Path, help="new lab directory for synthetic files")
    parser.add_argument("--gnu", action="store_true", help="also run GNU ddrescue test mode")
    args = parser.parse_args()
    if args.gnu and not (shutil.which("ddrescue") and shutil.which("mtype")):
        parser.error("GNU ddrescue and mtools are required for --gnu")
    if args.keep:
        triage.check(args.keep.parent, directory=True)
        args.keep.mkdir(mode=0o700)
        benchmark(args.keep, args.gnu)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            benchmark(Path(tmp).resolve(), args.gnu)
