"""Ephemeral, synthetic Windows runner test. No user device arguments."""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import struct
import tempfile

from recovery_lab import expect, make_volume
from win_disk import WindowsDisk, win_error
from windows import Spans, execute, Stop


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
            Dismount-DiskImage -ImagePath $env:TEST_VHD
        }
        if ((Get-DiskImage -ImagePath $env:TEST_VHD).Attached) { throw 'still attached' }
        """)


def run(folder):
    volume, _ = make_volume(folder / "truth.raw")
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
    expect(vhd.read_bytes() == original, "VHD changed")


if __name__ == "__main__":
    expect(os.environ.get("GITHUB_ACTIONS") == "true" and
           os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and
           os.environ.get("RUNNER_OS") == "Windows", "hosted Windows only")
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp).resolve())
    expect(not Path(tmp).exists(), "cleanup failed")
    print("VHD detached, unchanged; temporary directory removed")
