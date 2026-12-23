"""Synthetic, local P3.5 fixtures. All temporary files are owned by these tests."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tools"))
from recovery_lab import make_volume
from compare_history import picture, archive, fill
import copy_checks as checks
import history
import review


def inspect(data):
    return checks.embedded(io.BytesIO(data),len(data))


def bitflip(data,index):
    return data[:index]+bytes([data[index]^16])+data[index+1:]


class Content(unittest.TestCase):
    def test_png(self):
        data = picture(random.Random(35))
        self.assertEqual(inspect(data),"png_crc_ok")
        self.assertEqual(inspect(bitflip(data,4444)),"png_crc_mismatch")
        self.assertEqual(inspect(data[:-4]),"inconclusive")

    def test_zip_stored_and_deflated(self):
        for method in (0,8):
            data = archive(random.Random(35),method)
            self.assertEqual(inspect(data),"zip_crc_ok")
            self.assertEqual(inspect(bitflip(data,5555)),"zip_crc_mismatch")
            self.assertEqual(inspect(data[:-50]),"inconclusive")

    def test_unhandled_archive_is_not_damage(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf,"w",compression=zipfile.ZIP_BZIP2) as z:
            z.writestr("entry",b"payload")
        self.assertEqual(inspect(buf.getvalue()),"inconclusive")
        self.assertEqual(inspect(b"unrecognized"),"unchecked")

    def test_bounds(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf,"w") as z:
            for i in range(513):
                z.writestr(str(i),b"")
        self.assertEqual(inspect(buf.getvalue()),"inconclusive")
        self.assertEqual(checks.embedded(None,checks.LIMIT+1),"unchecked")

    def test_aligned_gap_with_neighbours(self):
        parts = [(0,4096,True),(4096,4096,False),(8192,4096,True)]
        data = random.Random(35).randbytes(12288)
        for value in (0,255):
            stream = io.BytesIO(fill(data,value))
            self.assertTrue(checks.fill_at_gap(stream,parts,4096))
            self.assertFalse(checks.fill_at_gap(stream,parts[:2],4096))
        self.assertFalse(checks.fill_at_gap(io.BytesIO(bytes(len(data))),parts,4096))
        self.assertFalse(checks.fill_at_gap(io.BytesIO(data),parts,4096))


class OfflineReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name)/"old.img"
        raw,items = make_volume(cls.base)
        cls.size = len(raw)
        cls.original = items[2][-1]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root/"report"
        self.saved = self.root/"saved"
        self.saved.mkdir()
        self.p = 24000*512
        self.table = self.root/"old.map"
        self.table.write_text(f"0 ? 1\n0 {self.p} +\n{self.p} 512 ?\n"
                              f"{self.p+512} {self.size-self.p-512} +\n")
        self.name = "SPLIT.BIN"
        self.copy = self.saved/self.name
        self.copy.write_bytes(self.original[:1024]+bytes(512)+self.original[1536:])

    def run_case(self,**options):
        return history.analyze(self.base,self.table,self.out,[self.name],copies=self.saved,**options)

    def test_default_defers_uniform_gap(self):
        result = self.run_case()
        self.assertEqual(result["copy_checks"],{"fill_suspect":1})
        self.assertEqual(result["statuses"],{"unverified_copy":1})
        self.assertFalse((self.out/"resume.json").exists())

    def test_reviewed_fill_only(self):
        data = self.copy.read_bytes()
        result = self.run_case(retry_fill=True)
        self.assertEqual(result["sweep_bytes"],512)
        self.assertEqual(json.loads((self.out/"resume.json").read_text())["plan"]["sweep"],
                         [[[self.p,512]]])
        self.assertEqual(data,self.copy.read_bytes())
        share = json.loads((self.out/"share.json").read_text())
        self.assertTrue(all(type(v) is bool for v in share.values()) and len(share)==4)

    def test_exclusion_wins(self):
        excluded = self.root/"skip.json"
        excluded.write_text(json.dumps(dict(unit="bytes",bad_intervals=[[self.p,self.p+1]])))
        result = self.run_case(retry_fill=True,exclude=excluded)
        self.assertEqual(result["statuses"],{"held":1})
        self.assertFalse((self.out/"resume.json").exists())

    def test_second_copy_prevents_read(self):
        prior = self.root/"prior"
        prior.mkdir()
        (prior/"00000000.bin").write_bytes(self.original)
        (prior/"index.json").write_text(json.dumps(dict(files=[
            dict(name=self.name,status="covered",output="00000000.bin")])))
        result = self.run_case(retry_fill=True,prior=prior)
        self.assertEqual(result["statuses"],{"unverified_copy":1})
        self.assertEqual(result["sweep_bytes"],0)

    def test_unknown_mutation_unresolved(self):
        self.copy.write_bytes(bitflip(self.original,1050))
        result = self.run_case(retry_fill=True)
        self.assertEqual(result["copy_checks"],{"unchecked":1})
        self.assertEqual(result["sweep_bytes"],0)

    def test_short_copy(self):
        self.copy.write_bytes(self.original[:-1])
        result = self.run_case()
        self.assertEqual(result["copy_checks"],{"size_mismatch":1})
        self.assertEqual(result["sweep_bytes"],512)

    def test_menu_direct_selection(self):
        actions = ["1",str(self.base),str(self.table),"",self.name,"",str(self.saved),
                   "","","",str(self.out),"2","y","0"]
        output = io.StringIO()
        with patch("builtins.input",side_effect=actions),redirect_stdout(output):
            review.menu()
        self.assertIn(self.name,output.getvalue())
        self.assertFalse((self.out/"resume.json").exists())

    def test_menu_end_to_end_no_names_by_default(self):
        selection = self.root/"wanted.json"
        selection.write_text(json.dumps([self.name]))
        actions = ["1",str(self.base),str(self.table),str(selection),str(self.saved),
                   "","","",str(self.out),"2","","3","0"]
        output = io.StringIO()
        with patch("builtins.input",side_effect=actions),redirect_stdout(output):
            review.menu()
        self.assertIn("균일한 채움",output.getvalue())
        self.assertNotIn(self.name,output.getvalue())
        self.assertNotIn(str(self.root),output.getvalue())
        self.assertEqual(sorted(f.name for f in self.out.iterdir()),["report.json","share.json"])

    def test_identical_damaged_copies_are_flagged(self):
        self.table.write_text(f"0 ? 1\n0 {self.size} +\n")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf,"w") as z:
            z.writestr("sample",self.original[:1300])
            z.comment = bytes(len(self.original)-buf.tell()-46-len("sample")-22)
        body = bitflip(buf.getvalue(),450)
        self.assertEqual(len(body),len(self.original))
        self.copy.write_bytes(body)
        image = self.root/"same.img"
        data = bytearray(self.base.read_bytes())
        for i,sector in enumerate([16384,16385,24000,24001]):
            part = body[512*i:512*(i+1)]
            data[sector*512:sector*512+len(part)] = part
        image.write_bytes(data)
        result = history.analyze(image,self.table,self.out,[self.name],copies=self.saved)
        self.assertEqual(result["statuses"],{"image_conflict":1})
        self.assertFalse((self.out/"resume.json").exists())

    def test_export_warning(self):
        self.table.write_text(f"0 ? 1\n0 {self.size} +\n")
        with patch("copy_checks.embedded",return_value="png_crc_mismatch"):
            result = self.run_case(export=True)
        self.assertEqual(result["statuses"],{"export_conflict":1})
        self.assertTrue(json.loads((self.out/"share.json").read_text())["needs_review"])
