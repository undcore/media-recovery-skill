"""Offline P2 regression tests. No device discovery."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from recovery_lab import make_volume
from files import recover, Image, recycle
from volumes import Entry, subset, Volume
from formats import carve
import rescue
from device import Stop, checkpoint


class Files(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sandbox = tempfile.TemporaryDirectory()
        cls.addClassCleanup(sandbox.cleanup)
        cls.raw = Path(sandbox.name) / "truth.img"
        cls.truth, cls.files = make_volume(cls.raw)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dest = self.root / "result"
        self.map = self.root / "read.map"

    def rows(self):
        return json.loads((self.dest / "index.json").read_text())["files"]

    def missing(self, a, n):
        self.map.write_text("0 ? 1\n" + (f"0 {a} +\n" if a else "") +
                            f"{a} {n} ?\n{a+n} {len(self.truth)-a-n} +\n")

    def test_fat16_selection(self):
        r = recover(self.raw, self.dest, complete=True, targets=["SPLIT.BIN", "wrong"])
        self.assertEqual(r["status_counts"], {"covered":1, "not_found":1})
        row = self.rows()[0]
        self.assertEqual(row["extents"], 2)
        self.assertEqual((self.dest/row["output"]).read_bytes(), self.files[2][-1])
        self.assertEqual(len(list(self.dest.glob("*.bin"))), 1)
        with self.assertRaises(FileExistsError):
            recover(self.raw, self.dest, complete=True, targets=["SPLIT.BIN"])

    def test_fragment_hole_and_patch_integrity(self):
        a = 24000*512
        self.missing(a, 512)
        recover(self.raw, self.dest, table=self.map, targets=["SPLIT.BIN"])
        row = self.rows()[0]
        self.assertEqual(row["missing_bytes"], 512)
        self.assertEqual(row["logical_pieces"], [[0, 1024], [1536, 465]])
        self.assertEqual(json.loads((self.dest/"missing.json").read_text()), [[[a, 512]]])
        patch = self.root/"patch"
        patch.mkdir()
        image = patch/"recovered.img"
        image.write_bytes(self.truth)
        rows = [(0, a, "?", "-"), (a, 512, "+", rescue.digest(self.truth[a:a+512])),
                (a+512, len(self.truth)-a-512, "?", "-")]
        (patch/"progress.map").write_bytes(checkpoint("test", rows, "partial", "windows-v1"))
        params = dict(table=self.map, patch=patch, targets=["SPLIT.BIN"])
        with self.assertRaises(Stop):
            recover(self.raw, self.root/"unchecked", **params)
        with image.open("r+b") as f:
            f.seek(a)
            f.write(bytes(512))
        with self.assertRaisesRegex(Stop, "output_changed"):
            recover(self.raw, self.root/"tamper", paired=True, **params)

    def test_unmapped_metadata(self):
        for start in (0, 257*512):
            self.missing(start, 512)
            with self.assertRaisesRegex(Stop, "missing_metadata"):
                recover(self.raw, self.dest, table=self.map, catalog=True)
            self.assertFalse(self.dest.exists())
        self.missing(512, 512)
        r = recover(self.raw, self.dest, table=self.map, targets=["NOTES.TXT", "SPLIT.BIN"])
        self.assertGreater(r["metadata_skipped"], 0)
        self.assertEqual([x["status"] for x in self.rows()], ["not_found", "covered"])

    def test_p0_map(self):
        job = self.root/"p0"
        rescue.run(self.raw, job, profile={"permanent":[[512,1]]})
        r = recover(job/"recovered.img", self.dest, table=job/"progress.map",
                    targets=["NOTES.TXT", "PHOTO.BMP"])
        self.assertEqual(r["status_counts"], {"incomplete":1,"covered":1})
        self.assertNotIn("output", self.rows()[0])

    def test_recycle_and_carve(self):
        hint = "old/notes.txt\0"
        b = b"\2"+bytes(7)+b"\1"+bytes(15)+len(hint).to_bytes(4,"little")+hint.encode("utf-16le")
        item = "$Recycle.Bin/user/$R123456.txt"
        items = [Entry(item, 1, [], b"x"), Entry(item.replace("/$R123","/$I123"), len(b), [], b)]
        self.assertEqual(recycle(None, items)[item], hint[:-1])
        src = self.root/"scan.img"
        src.write_bytes(b"%PDF-"+bytes(1200)+b"%%EOF"+bytes(326))
        self.map.write_text("0 ? 1\n0 512 +\n512 512 ?\n1024 512 +\n")
        self.dest.mkdir()
        with ExitStack() as stack:
            broken = Image(stack, src, self.map, 512)
            self.assertFalse(carve(broken, self.dest, 0, 1536, False))
            full = Image(stack, src, None, 512)
            self.assertEqual(carve(full, self.dest, 0, 1536, False)[0]["status"], "candidate")

    def test_backward_and_invalid_run(self):
        self.assertEqual(list(subset([(900, 20), (100, 25)], 10, 30)), [(910,10), (100,20)])
        vol = object.__new__(Volume)
        vol.size, vol.cluster = 8192, 4096
        attr = bytearray(70)
        attr[32] = 64
        attr[64] = 1
        with self.assertRaises(Stop):
            vol.runlist(attr)

    def test_private_cli(self):
        targets = self.root/"selection.json"
        targets.write_text('["../../PRIVATE","NOTES.TXT"]')
        cli = Path(__file__).resolve().parents[1]/".agents/skills/media-recovery/scripts/files.py"
        p = subprocess.run([sys.executable, "-B", cli, self.raw, self.dest,
                            "--complete", "--select", targets], capture_output=True)
        self.assertEqual(p.returncode, 1)
        self.assertNotIn(b"PRIVATE", p.stdout+p.stderr)
        self.assertNotIn(b"NOTES", p.stdout+p.stderr)
        self.assertEqual(self.rows()[0]["status"], "not_found")

    def test_bytes_are_independent_of_verification(self):
        result = recover(self.raw, self.dest, complete=True, targets=["NOTES.TXT","PHOTO.BMP"],
                         hashes={"NOTES.TXT":rescue.digest(self.files[0][-1]), "PHOTO.BMP":"0"*64})
        self.assertEqual(result["hash_counts"], {"match":1, "mismatch":1})
        self.assertEqual(result["status_counts"], {"covered":2})

    def test_torn_ntfs_record(self):
        record = bytearray(1024)
        record[:8] = b"FILE\x30\0\3\0"
        record[510] = 1
        with self.assertRaisesRegex(Stop, "torn_record"):
            object.__new__(Volume).record(record, 0)
