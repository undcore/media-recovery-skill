"""Platform-independent safety policy tests with no real device discovery."""
import errno
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".agents/skills/media-recovery/scripts"))
import device

MB = device.MIB


class MockDisk:
    def __init__(self, size=4*MB, unit=512):
        self.size, self.unit = size, unit
        self.fault = None
        self.reads = []

    def read(self, pos, size):
        self.reads.append((pos, size))
        if self.fault and pos <= self.fault < pos + size:
            raise OSError(errno.EIO, "test")
        return b"v" * size


class Policies(unittest.TestCase):
    def setUp(self):
        self.disk = MockDisk()
        self.out = io.BytesIO()
        self.rows = [(0, self.disk.size, "?", "-")]

    def exercise(self, space=lambda: 1000*MB, **kwargs):
        def save(parts, reason):
            self.rows = parts
            self.assertEqual(sum(p[1] for p in parts), self.disk.size)
            pos = 0
            for start, size, flag, checksum in parts:
                self.assertEqual(pos, start)
                if flag == "+":
                    self.assertEqual(device.digest(self.out.getvalue()[start:start+size]), checksum)
                pos += size
        return device.copy(self.disk, self.out, self.rows, save, space, lambda: False, **kwargs)

    def test_four_k_sector_and_pause(self):
        self.disk.unit = 4096
        self.disk.fault = MB + 4096
        self.assertEqual(self.exercise(pause_after=1)["status"], "paused")
        self.assertEqual(self.exercise()["finished_bytes"], 3*MB)
        self.assertEqual(self.exercise(refine=True)["finished_bytes"], 4*MB-4096)
        self.assertTrue(all(p % 4096 == n % 4096 == 0 for p, n in self.disk.reads))
        self.assertEqual(self.disk.reads.count((0, MB)), 1)

    def test_busy_or_disconnected(self):
        for code in (errno.ENODEV, errno.ETIMEDOUT, errno.EBUSY):
            self.disk.read = Mock(side_effect=OSError(code, "fixture"))
            self.assertEqual(self.exercise()["status"], "source_unavailable")
            self.assertEqual(self.disk.read.call_count, 1)
            self.assertEqual(self.out.getvalue(), b"")

    def test_stop_on_short_read(self):
        self.disk.read = Mock(return_value=b"x")
        result = self.exercise()
        self.assertEqual(result["status"], "short_read")
        self.assertEqual(result["finished_bytes"], 0)

    def test_latency_stops_after_current_io(self):
        with patch.object(device.time, "monotonic", side_effect=[0, 0, 11]):
            result = self.exercise()
        self.assertEqual(result["status"], "slow_read")
        self.assertEqual(len(self.disk.reads), 1)
        self.assertEqual(result["finished_bytes"], MB)

    def test_disconnect_during_sweep(self):
        self.disk.read = Mock(side_effect=[b"v"*MB, device.Stop("disconnected")])
        result = self.exercise()
        self.assertEqual(result["status"], "disconnected")
        self.assertEqual(result["finished_bytes"], MB)
        self.assertEqual(self.rows[-1][:3], (MB, 3*MB, "?"))

    def test_persistent_error_limit(self):
        self.disk.size = 64*MB
        self.rows = [(0, self.disk.size, "?", "-")]
        self.disk.read = Mock(side_effect=OSError(errno.EIO, "test"))
        result = self.exercise()
        self.assertEqual(result["status"], "error_limit")
        self.assertEqual(result["read_requests"], 16)
        self.assertEqual(result["finished_bytes"], 0)

    def test_space_limit(self):
        available = iter([200*MB, 1])
        result = self.exercise(space=lambda: next(available))
        self.assertEqual(result["status"], "space")
        self.assertEqual(result["finished_bytes"], MB)
        self.assertEqual(len(self.disk.reads), 1)

    def test_explicit_review(self):
        disk = SimpleNamespace(token="review", connect=Mock(side_effect=AssertionError))
        for token, safe in (("review", False), ("wrong", True), (None, False)):
            with self.assertRaisesRegex(device.Stop, "review_required"):
                device.execute(disk, token, safe)
        disk.connect.assert_not_called()

    def test_no_raw_output_or_partition_source(self):
        with patch.object(device.sys, "platform", "linux"), patch.object(device.platform, "machine",
                                                                          return_value="x86_64"):
            for source in ("sdx", "/dev/sda1", "/dev/loop0", "/dev/mapper/vg"):
                with self.assertRaises(device.Stop):
                    device.Disk(Path(source), Path("job"))

    def test_mounted_partition_and_holders(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            for directory in (path, path / "sdx1"):
                (directory / "holders").mkdir(parents=True)
            (path/"dev").write_text("8:0")
            (path/"sdx1/partition").touch()
            (path/"sdx1/dev").write_text("8:1")
            disk = SimpleNamespace(node=path)
            with patch.object(device, "mounted", return_value={"8:1": None}):
                with self.assertRaisesRegex(device.Stop, "mounted_source"):
                    device.Disk.check_mounts(disk)
            (path/"sdx1/holders/dm-0").touch()
            with patch.object(device, "mounted", return_value={}):
                with self.assertRaisesRegex(device.Stop, "source_in_use"):
                    device.Disk.check_mounts(disk)

    def test_changed_geometry_before_read(self):
        disk = SimpleNamespace(fd=-1, geometry=(3, MB, 512, 1))
        for changed in [(4, MB, 512, 1), (3, 2*MB, 512, 1), (3, MB, 4096, 1), (3, MB, 512, 0)]:
            with patch.object(device, "ioctl_geometry", return_value=changed):
                with self.assertRaisesRegex(device.Stop, "device_changed"):
                    device.Disk.verify(disk)
