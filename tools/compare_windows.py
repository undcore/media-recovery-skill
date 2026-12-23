"""Hosted, paired Windows trials. P2 runs unmodified from a separate pinned checkout."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import time

MB = 1 << 20
ROOT = Path(__file__).resolve().parents[1]
BASELINE = "1a938b0a295a24e281d8482b2a49074c756653cb"


def expect(value, reason):
    if not value:
        raise AssertionError(reason)


def populate(root):
    import msvcrt
    from win_disk import kernel, sparse
    rnd = random.Random(255)
    files = {}
    for i in range(6):
        files[f"large{i}.bin"] = rnd.randbytes(MB+8192)
    for i in range(24):
        files[f"small{i}.bin"] = rnd.randbytes(16384+i)
    for i in range(4):
        files[f"fault{i}.bin"] = rnd.randbytes(512*1024+8192)
    for name, data in files.items():
        (root/name).write_bytes(data)
    pattern = rnd.randbytes(256)
    packed = pattern*1024
    with (root/"packed.bin").open("x+b", buffering=0) as f:
        mode, written = ctypes.c_ushort(2), ctypes.c_uint32()
        expect(kernel().DeviceIoControl(msvcrt.get_osfhandle(f.fileno()), 0x9C040,
                                       ctypes.byref(mode), 2, None, 0, ctypes.byref(written), None),
               "NTFS compression setup")
        f.write(packed)
        os.fsync(f.fileno())
    files["packed.bin"] = packed
    with (root/"holes.bin").open("x+b", buffering=0) as f:
        sparse(f, MB)
        prefix, tail = rnd.randbytes(4096), rnd.randbytes(4096)
        f.write(prefix)
        f.seek(MB-4096)
        f.write(tail)
        os.fsync(f.fileno())
    files["holes.bin"] = prefix+bytes(MB-8192)+tail
    extended = root/"extended.bin"
    files["extended.bin"] = rnd.randbytes(55235)
    extended.write_bytes(files["extended.bin"])
    # Force an attribute list with named streams. Only the unnamed stream is selected.
    for i in range(18):
        Path(str(extended)+f":part{i}").write_bytes(rnd.randbytes(96))
    return files


def fixture(folder, raw, truth):
    from volumes import Volume, u

    class Raw:
        size = len(raw)

        def read(self, pos, n):
            return raw[pos:pos+n]

    start, length = u(raw, 454)*512, u(raw, 458)*512
    vol = Volume(Raw(), start, length)
    entries = vol.scan()
    boot = vol.boot
    first = start+vol.cluster*u(boot, 48, 8)
    mirror = start+vol.cluster*u(boot, 56, 8)
    print("geometry", start, length, vol.cluster, "boot backup",
          raw[start+length-512:start+length] == boot, "mirror", raw[mirror:mirror+4])
    print("special files found", [e.name for e in entries if e.name in list(truth)[-3:]])
    # Determine the damage independently of either reader using known payloads.
    faults, slow, gaps = [], [], []
    for name, data in list(truth.items())[:34]:
        pos = raw.index(data)+4096
        n = MB if name.startswith("large") else 4096 if name.startswith("small") else MB//2
        expect(pos % 512 == 0, "alignment")
        gaps.append([pos, n])
        if name.startswith("large"):
            slow.append([pos, n])
        if name.startswith("fault"):
            faults.append(pos+8192)
    print("early slow files", sum(p < gaps[6][0] for p,n in slow))
    print("MFT position", first, "first record signature", raw[first:first+4])
    expect(raw[mirror:mirror+4] == b"FILE" and raw[start+length-512:start+length] == boot,
           "backup structures required")
    return dict(size=len(raw), start=start, length=length, mft=first, mirror=mirror, slow=slow,
                faults=faults, gaps=gaps,
                hashes={k:hashlib.sha256(v).hexdigest() for k,v in truth.items()})


def make_copy(folder, raw, gaps):
    old = bytearray(raw)
    lines, pos = ["0 ? 1"], 0
    for p,n in sorted(gaps):
        expect(pos <= p and p % 512 == n % 512 == 0, "gaps")
        if p > pos:
            lines.append(f"{pos} {p-pos} +")
        lines.append(f"{p} {n} ?")
        old[p:p+n] = bytes(n)
        pos = p+n
    if pos < len(raw):
        lines.append(f"{pos} {len(raw)-pos} +")
    (folder/"base.img").write_bytes(old)
    (folder/"prior.map").write_text("\n".join(lines)+"\n")


def timed_trial(version, scenario, cfg, files, windows):
    from win_disk import WindowsDisk, win_error
    names = list(cfg["hashes"])[:34]
    base, table = Path("base.img"), Path("prior.map")
    budget = scenario == "limited"
    transient = scenario == "transient"
    faults = set(cfg["faults"])
    options = {"adaptive":True} if version != "P2" else {}
    # One clean output per invocation, including every repetition.
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        path = Path(tmp)
        job = path/"patch"
        start = time.perf_counter()
        files.recover(base, path/"initial", table=table, targets=names)
        wanted = windows.ranges(path/"initial"/"missing.json", cfg["size"], 512)
        expect(wanted.prefix[-1] == sum(n for _,n in cfg["gaps"]), "selection sizes")
        disk = WindowsDisk(job, vhd=Path.cwd()/"trial.vhd")
        original = disk.read
        requested = requests = failures = 0
        service = 0.0
        seen = []

        def read(pos, n):
            nonlocal requested, requests, failures, service
            expect(wanted.before(pos+n)-wanted.before(pos) == n, "off-plan read")
            expect(all(pos+n <= p or p+k <= pos for p,k in seen), "duplicate successful range")
            before = time.perf_counter()
            requested += n
            requests += 1
            try:
                # A slow region has a constant transfer rate for either scheduler.
                delayed = sum(max(0, min(pos+n,a+k)-max(pos,a)) for a,k in cfg["slow"])
                fault = next((a for a in faults if pos <= a < pos+n), None)
                if fault is not None:
                    if transient:
                        faults.remove(fault)
                    failures += 1
                    time.sleep(.09)
                    raise win_error(23)
                time.sleep(.001 if transient else .001+.24*delayed/MB)
                data = original(pos,n)
                seen.append((pos,n))
                return data
            finally:
                service += time.perf_counter()-before

        disk.read = read
        initial = windows.execute(disk, disk.token, True, wanted=wanted,
                                  seconds=1 if budget else 60, **options)
        if budget:
            expect(initial["status"] == "paused", "expected time budget")
        else:
            expect(initial["status"] == "partial", "sweep incomplete")
            result = windows.execute(disk, disk.token, True, wanted=wanted,
                                     resume=True, refine=True, **options)
            expect(result["selected_pending"] == (0 if transient else 4*512), "fault isolation")
        out = path/"final"
        files.recover(base, out, table=table, targets=names, patch=job, paired=True)
        elapsed = time.perf_counter()-start
        rows = json.loads((out/"index.json").read_text())["files"]
        exact = 0
        for row in rows:
            expect(row["status"] in ("covered","incomplete"), "unexpected status")
            if row["status"] == "covered":
                body = (out/row["output"]).read_bytes()
                expect(hashlib.sha256(body).hexdigest() == cfg["hashes"][row["name"]],
                       "incorrect completed payload")
                exact += 1
        expect(len(rows) == 34 and (budget or exact == (34 if transient else 30)), "full recovery control")
        print("TIMED", json.dumps(dict(version=version, scenario=scenario, exact=exact,
              seconds=round(elapsed,4), service=round(service,4), requests=requests,
              errors=failures, requested=requested, gained=sum(n for p,n in seen))))


def worker(version, scenario):
    root = ROOT/"p2-reference" if version == "P2" else ROOT
    scripts = root/".agents/skills/media-recovery/scripts"
    sys.path.insert(0, str(scripts))
    import files
    import windows
    from device import Stop
    expect(Path(files.__file__).parent == scripts and Path(windows.__file__).parent == scripts,
           "version isolation")
    cfg = json.loads(Path("config.json").read_text())
    if scenario in ("limited","full","transient"):
        return timed_trial(version, scenario, cfg, files, windows)
    names = list(cfg["hashes"])
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        directory = Path(tmp)
        result = dict(version=version, scenario=scenario, exact=0)
        start = time.perf_counter()
        try:
            out = directory/"offline"
            summary = files.recover(Path("base.img"), out, table=Path("prior.map"), targets=names)
            result["fallbacks"] = summary.get("fallbacks", [])
        except Stop as exc:
            result["stop"] = str(exc)
        result["seconds"] = round(time.perf_counter()-start, 4)
        if "stop" not in result:
            rows = json.loads((out/"index.json").read_text())["files"]
            for row in rows:
                if row["status"] == "covered":
                    body = (out/row["output"]).read_bytes()
                    expect(hashlib.sha256(body).hexdigest() == cfg["hashes"][row["name"]], "false positive")
                    result["exact"] += 1
        print("PAIR", json.dumps(result))
        if scenario in ("double", "no-boot"):
            expect("stop" in result, "unsafe fallback")
        elif version != "P2":
            expect(result["exact"] == 37, "unsupported target")
        elif scenario == "clean":
            expect(result["exact"] == 34, "P2 baseline changed")
        else:
            expect("stop" in result, "P2 metadata baseline changed")


def run_pair(folder, scenario, order=("P2","P2.5")):
    for version in order:
        subprocess.run([sys.executable, "-B", "-u", str(Path(__file__).resolve()), version, scenario],
                       cwd=folder, check=True, timeout=120)


def main(folder):
    from windows_files import formatted, SIZE
    from windows_lab import mounted
    ref = ROOT/"p2-reference"
    expect(subprocess.check_output(["git","-C",str(ref),"rev-parse","HEAD"],
                                   text=True).strip() == BASELINE, "reference version")
    vhd = folder/"trial.vhd"
    with formatted(vhd, "NTFS") as root:
        truth = populate(root)
    original = hashlib.sha256(vhd.read_bytes()).digest()
    raw = vhd.read_bytes()[:SIZE]
    config = fixture(folder, raw, truth)
    (folder/"config.json").write_text(json.dumps(config))
    boot = [config["start"], 512]
    mft = [config["mft"], 1024]
    cases = {"clean":[], "boot":[boot], "record":[mft], "both":[boot,mft],
             "double":[mft, [config["mirror"],1024]],
             "no-boot":[boot,[config["start"]+config["length"]-512,512]]}
    for name, holes in cases.items():
        make_copy(folder, raw, holes)
        run_pair(folder, name)
    make_copy(folder, raw, config["gaps"])
    prior = hashlib.sha256((folder/"base.img").read_bytes()).digest()
    with mounted(vhd):
        for repeat in range(3):
            for i, name in enumerate(("limited","full","transient")):
                order = ("P2","P2.5") if (repeat+i)%2 == 0 else ("P2.5","P2")
                run_pair(folder, name, order)
    expect(prior == hashlib.sha256((folder/"base.img").read_bytes()).digest(), "base changed")
    expect(original == hashlib.sha256(vhd.read_bytes()).digest(), "VHD changed")


if __name__ == "__main__":
    expect(os.environ.get("GITHUB_ACTIONS") == "true" and
           os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and
           os.environ.get("RUNNER_OS") == "Windows", "hosted Windows only")
    if len(sys.argv) == 3:
        worker(*sys.argv[1:])
        sys.exit(0)
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(tmp).resolve())
    expect(not Path(tmp).exists(), "cleanup")
    print("VHD detached and unchanged; all temporary data removed")
