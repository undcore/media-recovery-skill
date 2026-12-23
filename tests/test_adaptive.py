"""P2.5 regression tests using anonymous files and in-memory devices only."""
from contextlib import ExitStack
import io
import json
from pathlib import Path
import random
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".agents/skills/media-recovery/scripts"))
import adaptive
import device
import files
import windows
from ntfs_streams import Packed, decompress, stream
from volumes import Entry


class StreamTests(unittest.TestCase):
    def test_lznt1_back_reference_and_corruption(self):
        self.assertEqual(decompress(b"\x05\xb0\x08abc\x03\x20", 9), b"abcabcabc")
        self.assertEqual(decompress(b"\x03\x30abcd", 4), b"abcd")
        for bad in (bytes(8), b"\x03\xb0\x01abc", b"\x03\xb0\x00a", b"\xff\xbf"):
            with self.assertRaises(device.Stop):
                decompress(bad, 8)

    def test_sparse_and_compressed_coverage(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            base, table = root/"source", root/"table.map"
            base.write_bytes(b"\x05\xb0\x08abc\x03\x20"+bytes(2040))
            table.write_text("0 ? 1\n0 512 +\n512 512 ?\n1024 1024 +\n")
            image = files.Image(stack, base, table, 512)
            item = Entry("fixture", 1033, [(None,1024), (Packed(((0,1024),)),9)])
            self.assertEqual(list(files.physical_gaps(image, item)), [[512,512]])
            self.assertEqual(sum(n for _,n,ok in files.segments(image, item) if not ok), 9)
            row = {"missing_bytes":9}
            files.extract(image, item, root, 1, row, False)
            self.assertEqual((root/row["output"]).read_bytes(), bytes(1024))
            full = files.Image(stack, base, None, 512)
            row = {"missing_bytes":0}
            files.extract(full, item, root, 2, row, False)
            self.assertEqual((root/row["output"]).read_bytes(), bytes(1024)+b"abcabcabc")
            row = {"missing_bytes":0}
            item.runs[-1] = (Packed(((1024,512),)),9)
            files.extract(full, item, root, 3, row, False)
            self.assertEqual(row["status"], "invalid_compression")
            self.assertNotIn("output", row)
            self.assertFalse((root/"00000003.bin").exists())

    def test_multi_extent_continuation(self):
        def make(start, lcn):
            a = bytearray(68)
            a[8], a[16], a[24], a[32] = 1, start, start, 64
            a[49] = a[57] = 4
            a[64:] = bytes([17,1,lcn,0])
            return a
        first, second = make(0, 3), make(1, 1)
        self.assertEqual(stream([second,first], 512, 4096)[1], [(1536,512),(512,512)])
        for bad in (make(0,1), make(2,1), make(1,3), make(1,9)):
            with self.assertRaises(device.Stop):
                stream([first,bad], 512, 4096)

    def test_unsupported_encryption(self):
        a = bytearray(80)
        a[8], a[13], a[49], a[57] = 1, 64, 2, 2
        with self.assertRaises(device.Stop):
            stream([a], 512, 4096)


class AdaptiveTests(unittest.TestCase):
    def setUp(self):
        self.size = 4*device.MIB
        self.out = io.BytesIO()
        self.d = SimpleNamespace(unit=512, size=self.size, read=self.read)
        self.reads = []
        self.rows = [(0, self.size, "?", "-")]
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)

    def read(self, a, n):
        self.reads.append((a,n))
        return b"x"*n

    def invoke(self, groups, refine=False, stop=lambda:False, free=lambda:1<<30, avoid=None, reverse=False):
        path = Path(self.root.name)/"ranges.json"
        path.write_text(json.dumps(groups))
        wanted = windows.ranges(path, self.size, self.d.unit)
        parts,_ = windows.plan(self.rows, wanted, avoid or windows.Spans([]), windows.Spans([]))

        def save(rows, reason):
            self.rows = [(a,n,s.lstrip("!"),h) for a,n,s,h in rows]
            data = device.checkpoint("key",self.rows,reason)
            self.assertEqual(device.restore(data,self.out,"key",self.d), self.rows)

        return adaptive.copy(self.d, self.out, parts, save, free, stop, refine=refine,
                             groups=wanted.groups,reverse=reverse)

    def test_short_groups_pause_resume_and_overlap(self):
        m = device.MIB
        groups = [[[0,2*m]], [[3*m,512]], [[3*m+50,20]]]
        self.assertEqual(self.invoke(groups, stop=lambda:bool(self.reads))["status"], "paused")
        self.assertEqual(self.reads, [(3*m,512)])
        self.assertEqual(self.invoke(groups)["finished_bytes"], 2*m+512)
        self.assertEqual(self.invoke(groups)["read_requests"], 0)

    def test_reverse_large_range_and_refine(self):
        m = device.MIB
        groups = [[[0,3*m]]]
        self.invoke(groups,reverse=True,stop=lambda:len(self.reads)==2)
        self.assertEqual(self.reads,[(2*m,m),(m,m)])
        self.invoke(groups,reverse=True)
        self.assertEqual(self.reads[-1],(0,m))
        self.rows = [(0,self.size,"*","-")]
        self.reads.clear()
        def fault(p,n):
            self.reads.append((p,n))
            if p<=2*m-512<p+n:
                raise OSError(5,"read error")
            return b"x"*n
        self.d.read = fault
        self.invoke(groups,reverse=True,refine=True)
        self.assertEqual(self.reads[0],(3*m-65536,65536))
        self.assertEqual([(p,n) for p,n,s,_ in self.rows if s=="-"],[(2*m-512,512)])
        self.assertEqual(sum(n for _,n,s,_ in self.rows if s=="+"),3*m-512)

    def test_slow_group_moves_behind_peer(self):
        m = device.MIB
        with patch("adaptive.time.monotonic", side_effect=lambda: len(self.reads)*.15):
            result = self.invoke([[[0,2*m]],[[2*m,2*m]]])
        self.assertEqual([p for p,n in self.reads[:2]], [0,2*m])
        self.assertEqual(result["deferred_groups"], 2)
        self.assertEqual(result["status"], "finished")

    def test_fault_isolation_and_permanent_skip(self):
        self.d.unit = 4096
        bad = 8192
        def fail(a,n):
            if a <= bad < a+n:
                raise OSError(5, "fault")
            return self.read(a,n)
        self.d.read = fail
        groups = [[[0, self.size]]]
        self.invoke(groups)
        result = self.invoke(groups, refine=True)
        self.assertEqual(result["finished_bytes"], self.size-4096)
        self.assertEqual(sum(n for _,n in self.reads), self.size-4096)
        self.assertEqual(self.invoke(groups, refine=True)["read_requests"], 0)

    def test_limits(self):
        groups = [[[0,self.size]]]
        self.assertEqual(self.invoke(groups, free=lambda: 0)["status"], "space")
        self.d.read = lambda p,n: (_ for _ in ()).throw(device.Stop("disconnected"))
        self.assertEqual(self.invoke(groups)["status"], "disconnected")
        self.d.read = lambda p,n: (_ for _ in ()).throw(OSError(5,"fault"))
        r = self.invoke(groups)
        self.assertEqual((r["status"],r["errors"]), ("error_limit",16))

    def test_random_scopes(self):
        rng = random.Random(95)
        seen = set()
        avoid = windows.Spans([(0,5120)])
        for _ in range(12):
            groups = [[[rng.randrange(128)*512,rng.randint(1,16)*512] for i in range(3)]
                      for j in range(12)]
            for group in groups:
                for a,n in group:
                    seen.update(range(max(a//512,10),(a+n)//512))
            r = self.invoke(groups, avoid=avoid)
            self.assertEqual(r["finished_bytes"], len(seen)*512)
            self.assertEqual(sum(n for _,n in self.reads), len(seen)*512)
