"""Windows x64 source. No device mutations, automatic reconnects or drive-letter input."""
import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager
import errno
import json
import mmap
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time

from device import MIB, Stop, guard
from rescue import digest, encode
from triage import check


# Arguments go through environment variables, never through string interpolation.
PROBE = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
if ($env:MR_VHD) {
  $v = Get-DiskImage -ImagePath $env:MR_VHD
  if (!$v.Attached) { throw 'detached' }
  $s = Get-Disk -Number $v.Number
} else {
  $s = Get-Disk -Number ([int]$env:MR_NUM)
}
$p = @(Get-Partition -DriveLetter $env:MR_DEST)
$d = @(Get-Disk -Number $p[0].DiskNumber)
$vol = @(Get-Volume -DriveLetter $env:MR_DEST)
if (@($s).Count -ne 1 -or $p.Count -ne 1 -or $d.Count -ne 1 -or $vol.Count -ne 1) {
  throw 'ambiguous'
}
@{
  number = [int]$s.Number
  bus = [int]$s.CimInstanceProperties['BusType'].Value
  size = [long]$s.Size
  sector = [int]$s.LogicalSectorSize
  uid = [string]$s.UniqueId
  serial = [string]$s.SerialNumber
  model = [string]$s.FriendlyName
  offline = $s.IsOffline
  readonly = $s.IsReadOnly
  boot = $s.IsBoot
  system = $s.IsSystem
  clustered = $s.IsClustered
  destination = [int]$d[0].Number
  destbus = [int]$d[0].CimInstanceProperties['BusType'].Value
  destfs = [string]$vol[0].FileSystem
  destready = ($d[0].IsOffline -eq $false -and $d[0].IsReadOnly -eq $false)
} | ConvertTo-Json -Compress
"""


def policy(meta, virtual):
    guard(meta["number"] >= 0 and meta["number"] != meta["destination"], "same_disk")
    guard(meta["destfs"] == "NTFS" and meta["destready"] is True, "destination_not_ready")
    guard(all(meta[k] is False for k in ("boot", "system", "clustered")), "protected_disk")
    guard(meta["readonly"] is True, "source_not_read_only")
    guard(meta["sector"] in (512, 4096) and meta["size"] > 0 and
          meta["size"] % meta["sector"] == 0, "bad_geometry")
    if virtual:
        guard(meta["bus"] == 15, "not_a_file_backed_disk")
    else:
        guard(meta["offline"] is True, "source_not_offline")
        guard(meta["bus"] in (7, 11) and meta["destbus"] in (7, 11, 17), "unsupported_topology")
        for key in ("uid", "serial"):
            ident = meta[key].strip().casefold()
            guard(len(ident) >= 6 and len(set(ident)) >= 3 and
                  ident not in ("unknown", "default", "123456789", "1234567890"), "unstable_identity")


def kernel():
    k = c.WinDLL("kernel32", use_last_error=True)
    ptr = c.POINTER(w.DWORD)
    specs = {
        "CreateFileW": (w.HANDLE, [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]),
        "CloseHandle": (w.BOOL, [w.HANDLE]),
        "DeviceIoControl": (w.BOOL, [w.HANDLE, w.DWORD, w.LPVOID, w.DWORD,
                                     w.LPVOID, w.DWORD, ptr, w.LPVOID]),
        "SetFilePointerEx": (w.BOOL, [w.HANDLE, c.c_longlong, w.LPVOID, w.DWORD]),
        "SetEndOfFile": (w.BOOL, [w.HANDLE]),
        "ReadFile": (w.BOOL, [w.HANDLE, w.LPVOID, w.DWORD, ptr, w.LPVOID]),
    }
    for name, (restype, args) in specs.items():
        f = getattr(k, name)
        f.restype, f.argtypes = restype, args
    return k


def sparse(image, size):
    import msvcrt
    returned = w.DWORD()
    # FSCTL_SET_SPARSE on the newly created NTFS destination file only.
    k, handle = kernel(), msvcrt.get_osfhandle(image.fileno())
    guard(k.DeviceIoControl(handle, 0x900C4, None, 0, None, 0, c.byref(returned), None),
          "sparse_failed")
    # Set only the logical end. Avoid CRT resizing paths that can write zero blocks.
    image.seek(size)
    guard(k.SetEndOfFile(handle), "sparse_size_failed")
    image.seek(0)


def win_error(code):
    if code in (23, 1117):  # ERROR_CRC or ERROR_IO_DEVICE
        return OSError(errno.EIO, "read_error")
    if code in (21, 55, 433, 483, 1167):
        return Stop("disconnected")
    return Stop("timeout" if code in (121, 1460) else "source_unavailable")


class WindowsDisk:
    readfile_seconds = 0.0

    def __init__(self, job, number=None, vhd=None):
        guard(sys.platform == "win32" and c.sizeof(c.c_void_p) == 8, "windows_x64_required")
        guard((number is None) != (vhd is None), "select_one_source")
        reserved = os.path.isreserved(job) if hasattr(os.path, "isreserved") else job.is_reserved()
        guard(job.is_absolute() and re.fullmatch("[A-Za-z]:", job.drive)
              and job.name and not job.name.endswith((" ", ".")) and ":" not in job.name
              and not reserved, "absolute_local_job_required")
        self.job, self.number, self.vhd = job, number, vhd
        self.parent = check(job.parent, directory=True)
        if vhd is not None:
            guard(vhd.is_absolute() and vhd.suffix.lower() in (".vhd", ".vhdx"), "vhd_path_required")
            check(vhd)
        else:
            guard(type(number) is int and number >= 0, "invalid_disk_number")
        self.meta = self.probe()
        self.size, self.unit = self.meta["size"], self.meta["sector"]
        self.key = self.fingerprint()
        self.token = digest(encode([self.key, str(job), self.parent.st_dev, self.parent.st_ino,
                                    self.meta["number"], self.meta["destination"]]))[:20]

    def probe(self):
        env = dict(os.environ, MR_NUM=str(self.number), MR_VHD=str(self.vhd or ""),
                   MR_DEST=self.job.drive[0])
        ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run([str(ps), "-NoProfile", "-NonInteractive", "-Command", PROBE],
                                env=env, capture_output=True, timeout=45,creationflags=subprocess.CREATE_NO_WINDOW)
        guard(result.returncode == 0, "storage_metadata_unavailable")
        meta = json.loads(result.stdout.decode("utf-8-sig"))
        policy(meta, self.vhd is not None)
        if self.number is not None:
            guard(meta["number"] == self.number, "disk_changed")
        return meta

    def fingerprint(self):
        if self.vhd is not None:
            s = check(self.vhd)
            values = ["vhd", s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns]
        else:
            values = ["disk", self.meta["uid"], self.meta["serial"], self.meta["model"]]
        return digest(encode(values + [self.size, self.unit]))

    def ioctl(self, code, length):
        out, n = c.create_string_buffer(length), w.DWORD()
        if not self.k.DeviceIoControl(self.handle, code, None, 0, out, length, c.byref(n), None):
            raise Stop("device_control_failed")
        guard(n.value >= length, "short_metadata")
        return out.raw

    def verify(self):
        kind, num, _ = struct.unpack("<III", self.ioctl(0x2D1080, 12))
        size, = struct.unpack("<Q", self.ioctl(0x7405C, 8))
        guard(kind == 7 and num == self.meta["number"] and size == self.size, "device_changed")
        if self.vhd is None:
            attrs = struct.unpack_from("<Q", self.ioctl(0x700F0, 16), 8)[0]
            guard(attrs & 3 == 3, "offline_or_readonly_lost")

    @contextmanager
    def connect(self):
        self.k = kernel()
        path = "\\\\.\\PhysicalDrive" + str(self.meta["number"])
        # GENERIC_READ, shared access, OPEN_EXISTING, FILE_FLAG_NO_BUFFERING
        self.handle = self.k.CreateFileW(path, 0x80000000, 3, None, 3, 0x20000000, None)
        guard(self.handle not in (None, w.HANDLE(-1).value), "read_handle_unavailable")
        try:
            self.verify()
            guard(self.probe() == self.meta and self.key == self.fingerprint(), "device_changed")
            guard(os.path.samestat(self.parent, check(self.job.parent, directory=True)), "destination_changed")
            with mmap.mmap(-1, MIB) as buf:
                self.buffer = buf
                yield self
        finally:
            self.k.CloseHandle(self.handle)

    def read(self, pos, length):
        self.verify()
        guard(0 <= pos and 0 < length <= MIB and pos+length <= self.size
              and pos % self.unit == length % self.unit == 0, "alignment")
        guard(self.k.SetFilePointerEx(self.handle, pos, None, 0), "seek_failed")
        address = c.addressof(c.c_char.from_buffer(self.buffer))
        n = w.DWORD()
        start = time.perf_counter()
        ok = self.k.ReadFile(self.handle, address, length, c.byref(n), None)
        if not ok:
            code = c.get_last_error()
        self.readfile_seconds += time.perf_counter()-start
        if not ok:
            self.verify()
            raise win_error(code)
        guard(n.value == length, "short_read")
        self.verify()
        return self.buffer[:length]
