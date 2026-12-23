"""Offline GUI model tests. No display or disk device is required."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tools"))
from recovery_lab import make_volume
from project import Project, load, visible, local
from device import Stop
import files
import history


class Projects(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = tempfile.TemporaryDirectory()
        cls.addClassCleanup(d.cleanup)
        cls.image = Path(d.name)/"offline.img"
        raw,objects = make_volume(cls.image)
        cls.data = objects[2][-1]
        cls.length = len(raw)

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder = Path(d.name)
        self.table = self.folder/"copy.map"
        self.out = self.folder/"검토 결과"
        pos = 24000*512
        self.table.write_text(f"0 ? 1\n0 {pos} +\n{pos} 512 ?\n{pos+512} {self.length-pos-512} +\n")
        self.inputs = dict(image=str(self.image),table=str(self.table))
        self.names = {"SPLIT.BIN","NOTES.TXT"}

    def test_no_output_until_saved(self):
        project = Project(self.inputs)
        self.assertEqual(project.rows["SPLIT.BIN"]["missing_bytes"],512)
        p = project.preview(self.names)
        self.assertEqual(p.report["summary"]["sweep_bytes"],512)
        self.assertEqual(list(self.folder.iterdir()),[self.table])
        project.save(self.out,self.names,p)
        doc = load(self.out/"project.json")
        self.assertEqual(doc["selection"],sorted(self.names))
        again = Project(doc["inputs"],doc["unit"],doc["offset"])
        self.assertEqual(p,again.preview(doc["selection"]))
        self.assertEqual(again.change_since(doc,p),0)
        self.assertIsNone(again.change_since(doc,again.preview(["NOTES.TXT"])))
        self.assertIsNone(again.change_since(dict(doc,base_stamp="other"),p))
        for f in ["share.json","resume.json"]:
            text = (self.out/f).read_text()
            self.assertNotIn("SPLIT",text)
            self.assertNotIn(self.folder.name,text)

    def test_same_plan_as_cli_engine(self):
        project = Project(self.inputs)
        p = project.preview(self.names)
        history.analyze(self.image,self.table,self.out,sorted(self.names))
        self.assertEqual(p.plan,json.loads((self.out/"resume.json").read_text()))
        self.assertEqual(p.report,json.loads((self.out/"report.json").read_text()))

    def test_reject_changed_selection(self):
        project = Project(self.inputs)
        p = project.preview(self.names)
        with self.assertRaisesRegex(Stop,"stale_review"):
            project.save(self.out,{"NOTES.TXT"},p)
        self.assertFalse(self.out.exists())

    def test_changed_input(self):
        project = Project(self.inputs)
        p = project.preview(self.names)
        self.table.write_text("changed")
        with self.assertRaisesRegex(Stop,"changed_project"):
            project.save(self.out,self.names,p)
        self.assertFalse(self.out.exists())

    def test_changed_saved_copy(self):
        copies = self.folder/"older"
        copies.mkdir()
        copy = copies/"SPLIT.BIN"
        copy.write_bytes(self.data)
        project = Project(dict(self.inputs,copies=str(copies)))
        p = project.preview(self.names)
        self.assertIsNone(p.plan)
        copy.write_bytes(bytes(len(self.data)))
        with self.assertRaises(Stop):
            project.save(self.out,self.names,p)
        self.assertFalse(self.out.exists())

    def test_reject_input_destination(self):
        copies = self.folder/"older"
        copies.mkdir()
        project = Project(dict(self.inputs,copies=str(copies)))
        with self.assertRaisesRegex(Stop,"inside_input"):
            project.save(copies/"output",set(),None)

    def test_safe_blank_project(self):
        project = Project(self.inputs)
        project.save(self.out,set(),None)
        self.assertEqual(load(self.out/"project.json")["selection"],[])
        self.assertFalse((self.out/"resume.json").exists())
        with self.assertRaisesRegex(Stop,"existing_output"):
            project.save(self.out,set(),None)
        with self.assertRaisesRegex(Stop,"review_required"):
            project.save(self.folder/"other",self.names,None)

    def test_dont_follow_manifest_paths(self):
        doc = dict(version="media-project-1",inputs=self.inputs,unit=512,offset=None,
                   selection=["NOTES.TXT"])
        file = self.folder/"new.json"
        file.write_text(json.dumps(doc))
        with patch("project.stamp",side_effect=AssertionError):
            self.assertEqual(load(file),doc)
        doc["inputs"]["unknown"]="anything"
        file.write_text(json.dumps(doc))
        with self.assertRaises(Stop):
            load(file)

    def test_invalid_paths_before_stat(self):
        for name in ("relative",r"\\server\folder",r"\\.\device",r"\\?\volume",
                     str(self.folder/".."/"other"),"bad\nname"):
            with self.assertRaises(Stop):
                local(name)
        with self.assertRaisesRegex(Stop,"bad_geometry"):
            Project(self.inputs,unit=4096,offset=512)
        with self.assertRaisesRegex(Stop,"check_pair"):
            Project(dict(self.inputs,patch=str(self.folder)))

    def test_preview_cannot_export(self):
        with self.assertRaisesRegex(Stop,"preview_only"):
            history.analyze(self.image,self.table,None,sorted(self.names),export=True)
        with self.assertRaisesRegex(Stop,"catalog_only"):
            files.recover(self.image,None,table=self.table,targets=sorted(self.names))

    def test_filter_folder_boundaries_and_duplicates(self):
        rows = {"a/사진.jpg":dict(status="held",missing_bytes=5),
                "ab/사진.jpg":dict(status="pending",missing_bytes=30),
                "a/b/사진.jpg":dict(status="unverified_copy",missing_bytes=10),
                "a/b/doc.zip":dict(status="map_covered",copy_checks=["zip_crc_mismatch"])}
        self.assertEqual(visible(rows,set(),"a","JPG"),["a/사진.jpg","a/b/사진.jpg"])
        self.assertEqual(visible(rows,set(),mode="held"),["a/사진.jpg"])
        self.assertEqual(visible(rows,set(),mode="review"),["a/b/사진.jpg","a/b/doc.zip"])
        self.assertEqual(visible(rows,{"ab/사진.jpg"},mode="selected"),["ab/사진.jpg"])

    def test_large_folder(self):
        rows = {f"group{i%20}/sample{i}.zip":dict(status="pending") for i in range(20000)}
        self.assertEqual(len(visible(rows,set(),"group1","ZIP","read")),1000)
