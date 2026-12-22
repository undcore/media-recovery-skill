"""Ephemeral, synthetic Windows runner test. No user device arguments."""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import tempfile

from recovery_lab import expect, make_volume
from win_disk import WindowsDisk, PROBE


def storage(path, script):
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'; " + script],
                   env=dict(os.environ, TEST_VHD=str(path)), check=True, timeout=60)


@contextmanager
def mounted(path):
    try:
        storage(path, "Mount-DiskImage -ImagePath $env:TEST_VHD -Access ReadOnly -NoDriveLetter")
        yield
    finally:
        storage(path, """
        if ((Get-DiskImage -ImagePath $env:TEST_VHD).Attached) {
            Dismount-DiskImage -ImagePath $env:TEST_VHD
        }
        if ((Get-DiskImage -ImagePath $env:TEST_VHD).Attached) { throw 'still attached' }
        """)


def run(folder):
    truth, _ = make_volume(folder / "truth.raw")
    vhd = folder / "synthetic.vhd"
    # Create only a new fixed container. No select, format or partition commands.
    script = folder / "create.txt"
    script.write_text(f'create vdisk file="{vhd}" maximum=16 type=fixed\n', encoding="ascii")
    subprocess.run(["diskpart.exe", "/s", str(script)], check=True, timeout=60)
    expect(vhd.stat().st_size == len(truth)+512, "VHD size")
    with vhd.open("r+b") as stream:
        stream.write(truth)
    original = vhd.read_bytes()
    with mounted(vhd):
        storage(vhd, "$env:MR_VHD=$env:TEST_VHD; $env:MR_DEST='C'; " + PROBE.strip() + " | Out-Null")
        disk = WindowsDisk(folder / "job", vhd=vhd)
        with disk.connect():
            expect(disk.read(0, 512) == truth[:512], "boot sector")
            expect(disk.read(len(truth)-512, 512) == truth[-512:], "final sector")
        print("Windows raw VHD: first and final sectors match")
    expect(vhd.read_bytes() == original, "VHD changed")


if __name__ == "__main__":
    expect(os.environ.get("GITHUB_ACTIONS") == "true" and
           os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and
           os.environ.get("RUNNER_OS") == "Windows", "hosted Windows only")
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp).resolve())
    expect(not Path(tmp).exists(), "cleanup failed")
    print("VHD detached, unchanged; temporary directory removed")
