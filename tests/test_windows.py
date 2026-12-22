"""Synthetic policy and job tests. Never discover host storage."""
from contextlib import nullcontext
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".agents/skills/media-recovery/scripts"))
import win_disk
import windows as win
import triage
from device import Stop, MIB


class Fake:
    size, unit, token, key = 3*MIB, 512, "test", "first"

    def __init__(self, root):
        self.job = root / "result"
        self.requests = []

    def connect(self):
        return nullcontext()

    def read(self, pos, n):
        self.requests.append((pos, n))
        return b"a"*n


class Windows(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.disk = Fake(self.root)
        self.all = win.Spans([(0, self.disk.size)])
        self.out = self.disk.job / "recovered.img"
        self.base = self.root / "old.img"
        self.map = self.root / "old.json"
        self.data = dict(disk_size=3*MIB, stats=dict(rescued_bytes=MIB, skipped_bytes=0,
                         untested_bytes=2*MIB, bad_bytes=0),
                         intervals=[[0, MIB, "+"], [MIB, 3*MIB, "?"]])
        self.map.write_text(json.dumps(self.data))
        self.legacy = dict(base=self.base, legacy_map=self.map, accept=True)
        stub = patch.object(win, "sparse", side_effect=lambda image, n: image.truncate(n))
        stub.start()
        self.addCleanup(stub.stop)

    def copy(self, wanted=None, **kw):
        return win.execute(self.disk, "test", True, wanted=wanted or self.all, **kw)

    def test_policy(self):
        meta = dict(number=4, destination=5, bus=7, destbus=17, destfs="NTFS", destready=True,
                    boot=False, system=False, clustered=False, readonly=True, offline=True,
                    uid="abc12345", serial="abcdef90", size=MIB, sector=4096)
        win_disk.policy(meta, False)
        for k, v in dict(destination=4, destfs="FAT", destready=False, boot=True, system=True,
                         clustered=True, readonly=False, offline=False, uid="", serial="00000000",
                         bus=15, destbus=15, sector=4095, size=123).items():
            with self.subTest(field=k), self.assertRaises(Stop):
                win_disk.policy({**meta, k:v}, False)
        with self.assertRaises(Stop):
            win_disk.policy(meta, True)
        win_disk.policy(dict(meta, bus=15, offline=False), True)
        for code in (21, 55, 433, 483, 1167, 121, 1460, 5):
            self.assertIsInstance(win_disk.win_error(code), Stop)

    def test_exclude_and_reselect(self):
        self.map.write_text("[[[3,510],[511,2]],[[1048576,12]]]")
        selected = win.ranges(self.map, self.disk.size, 512)
        r = self.copy(selected, avoid=win.Spans([(0, 512)]))
        self.assertEqual((r["selected_bytes"], r["avoided_bytes"], r["selected_pending"]),
                         (1024, 512, 0))
        self.assertEqual(self.disk.requests, [(512, 512), (MIB, 512)])
        self.assertEqual(self.copy(selected, resume=True)["new_source_bytes"], 512)
        self.assertEqual(self.copy(resume=True)["new_source_bytes"], 3*MIB-1536)
        self.assertEqual(self.out.read_bytes(), b"a"*(3*MIB))
        self.assertEqual(self.copy(resume=True)["read_requests"], 0)

    def test_legacy_and_stale_holes(self):
        self.base.write_bytes(b"b"*MIB+b"z"*(2*MIB))
        r = self.copy(**self.legacy)
        self.assertEqual((r["status"], r["provisional_bytes"], r["new_source_bytes"]),
                         ("provisional", MIB, 2*MIB))
        self.assertEqual(self.disk.requests, [(MIB, MIB), (2*MIB, MIB)])
        self.assertEqual(self.out.read_bytes(), b"b"*MIB+b"a"*(2*MIB))
        summary = triage.read_map(self.disk.job / "progress.map")
        self.assertEqual((summary["provisional_bytes"], summary["source_bytes"]), (MIB, 2*MIB))
        self.assertEqual(self.base.read_bytes(), b"b"*MIB+b"z"*(2*MIB))
        with self.assertRaises(Stop):
            self.copy(resume=True)
        self.data["intervals"] = [[0, 2*MIB, "?"], [2*MIB, 3*MIB, "+"]]
        self.map.write_text(json.dumps(self.data))
        with self.assertRaises(Stop):
            self.copy(resume=True, **self.legacy)

    def test_offline_plan(self):
        self.base.write_bytes(b"z"*self.disk.size)
        targets = self.root / "spans.json"
        targets.write_text("[[[0,512],[1048575,2]]]")
        r = win.offline(self.base, self.map, 512, targets, None)
        self.assertEqual((r["provisional_bytes"], r["unconfirmed_bytes"]), (1024, 512))
        self.assertFalse(self.disk.job.exists())

    def test_legacy_validation(self):
        self.base.write_bytes(b"b"*self.disk.size)
        with self.assertRaises(Stop):
            self.copy(base=self.base, legacy_map=self.map)
        for first in ([1, MIB, "+"], [0, MIB-1, "+"], [0, MIB, "-"], [0, MIB, "x"]):
            self.data["intervals"][0] = first
            self.map.write_text(json.dumps(self.data))
            with self.assertRaises(Stop):
                self.copy(**self.legacy)
        self.assertFalse(self.disk.job.exists())
        self.assertFalse(self.disk.requests)

    def test_resume_identity_and_tamper(self):
        self.assertEqual(self.copy(stopped=lambda: len(self.disk.requests) == 1)["status"], "paused")
        self.disk.key = "replacement"
        with self.assertRaisesRegex(Stop, "job_mismatch"):
            self.copy(resume=True)
        self.disk.key = "first"
        with self.out.open("r+b") as f:
            f.write(b"x")
        with self.assertRaisesRegex(Stop, "output_changed"):
            self.copy(resume=True)
        self.assertEqual(len(self.disk.requests), 1)

    def test_time_limit(self):
        with patch("time.monotonic", side_effect=lambda: 2*len(self.disk.requests)):
            result = self.copy(seconds=1)
        self.assertEqual((result["status"], result["selected_pending"]), ("paused", 2*MIB))
        self.assertEqual(self.copy(resume=True)["new_source_bytes"], 2*MIB)

    def test_missing_gate(self):
        for token, safe in (("wrong", True), ("test", False)):
            with self.assertRaises(Stop):
                win.execute(self.disk, token, safe, wanted=self.all)
        self.assertFalse(self.disk.job.exists())
