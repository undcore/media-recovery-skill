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
    expect(original == hashlib.sha256(vhd.read_bytes()).digest(), "VHD changed")


if __name__ == "__main__":
    expect(os.environ.get("GITHUB_ACTIONS") == "true" and
           os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and
           os.environ.get("RUNNER_OS") == "Windows", "hosted Windows only")
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(tmp).resolve())
    expect(not Path(tmp).exists(), "cleanup")
    print("VHD detached and unchanged; all temporary data removed")
