"""Synthetic flat sources only. No hardware enumeration."""
from pathlib import Path
from threading import Event
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from recovery_lab import make_volume
from device import Stop
from guided import ImageReader, matches
from live import recover
from meter import Meter
from project import Project, load


def fixture(folder):
    source = folder/"donor.img"
    raw,objects = make_volume(source)
    names = ["NOTES.TXT","PHOTO.BMP","SPLIT.BIN","LATE.TXT"]
    data = {n:f[-1] for n,f in zip(names,objects)}
    missing = [(512,1),(8192,25),(16384,2),(24000,2),(30000,2)]
    base,table,hashes = folder/"base.img",folder/"status.map",folder/"hash.json"
    damaged = bytearray(raw)
    rows = ["0 ? 1"]
    cursor = 0
    for i,n in missing:
        p,k = i*512,n*512
        rows.extend([f"{cursor} {p-cursor} +",f"{p} {k} ?"])
        damaged[p:p+k] = bytes(k)
        cursor = p+k
    rows.append(f"{cursor} {len(raw)-cursor} +")
    base.write_bytes(damaged)
    table.write_text("\n".join(rows)+"\n")
    hashes.write_text(json.dumps({n:hashlib.sha256(b).hexdigest() for n,b in data.items()}))
    return dict(image=str(base),table=str(table),hashes=str(hashes)),source,data


class Guided(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.values,self.source,self.data = fixture(self.root)
        self.project = Project(self.values)
        self.names = matches(self.data,"사진과 문서")
        self.preview = self.project.preview(self.names)
        self.pause = Event()
        self.job = self.root/"patch"

    def run_pass(self,engine="auto"):
        self.meter = Meter()
        self.project,self.preview,result = recover(self.project,self.preview,str(self.source),
            str(self.job),30,True,self.pause,self.meter,profile="사진",engine=engine)
        return result

    def roundtrip(self,engine):
        self.assertEqual(self.names,{"PHOTO.BMP","NOTES.TXT","LATE.TXT"})
        original = ImageReader.read
        reads = []
        def read(d,p,n):
            reads.append((p,n))
            data = original(d,p,n)
            if len(reads)==1:
                self.pause.set()
                time.sleep(.11)
            return data
        with patch.object(ImageReader,"read",read):
            first = self.run_pass(engine)
            self.assertEqual(first["status"],"paused")
            self.assertEqual(reads,[(8192*512,25*512)])
            self.assertGreaterEqual(max(self.meter.latest["latency"]),3)
            saved = self.root/"session"
            self.project.save(saved,self.names,self.preview)
            doc = load(saved/"project.json")
            self.project = Project(doc["inputs"],paired=True,baseline=doc)
            self.preview = self.project.preview(doc["selection"])
            self.pause.clear()
            self.assertTrue(self.run_pass(engine)["pass_complete"])
        self.assertEqual(reads[1:],[(512*512,512),(30000*512,1024)])
        self.assertEqual(self.preview.report["summary"]["statuses"],{"image_verified":3})
        out = self.root/"export"
        self.project.export(out,self.preview)
        for row in json.loads((out/"report.json").read_text())["files"]:
            self.assertEqual((out/row["output"]).read_bytes(),self.data[row["name"]])

    def test_flat(self):
        self.roundtrip("auto")

    @unittest.skipUnless(sys.platform.startswith("linux") and Path("/usr/bin/ddrescue").is_file(),
                         "GNU installed in the reference job")
    def test_gnu(self):
        self.roundtrip("gnu")

    def test_wrong_donor_bytes(self):
        with self.source.open("r+b") as f:
            f.seek(8192*512)
            f.write(bytes(512))
        self.run_pass()
        self.assertEqual(self.preview.report["summary"]["statuses"]["hash_conflict"],1)
        self.assertTrue(self.preview.share["needs_review"])

    def test_reject_base_as_donor(self):
        self.source = Path(self.values["image"])
        with self.assertRaisesRegex(Stop,"same_image"):
            self.run_pass()
        self.assertFalse(self.job.exists())

    def test_reject_wrong_size(self):
        self.source.write_bytes(bytes(512))
        with self.assertRaisesRegex(Stop,"wrong_geometry"):
            self.run_pass()

    def test_changed_donor_resume(self):
        self.pause.clear()
        original = ImageReader.read
        def read(d,p,n):
            self.pause.set()
            return original(d,p,n)
        with patch.object(ImageReader,"read",read):
            self.run_pass()
        self.pause.clear()
        other = self.root/"other.raw"
        shutil.copyfile(self.source,other)
        self.source = other
        with self.assertRaisesRegex(Stop,"job_mismatch"):
            self.run_pass()

    def test_cli_review_confirm_and_extract(self):
        script = Path(__file__).resolve().parents[1]/".agents/skills/media-recovery/scripts/mission.py"
        def call(action,*extra):
            cmd = [sys.executable,"-B",str(script),action,self.values["image"],self.values["table"],
                   "--donor",str(self.source),"--job",str(self.job),"--hashes",self.values["hashes"],
                   "--export",str(self.root/"output"),*extra]
            response = subprocess.run(cmd,capture_output=True,timeout=25)
            return response.returncode,json.loads(response.stdout)
        code,review = call("review")
        self.assertEqual(code,0)
        self.assertEqual(review["selected"],3)
        self.assertEqual(call("run","--confirm","invalid")[0],2)
        self.assertFalse(self.job.exists())
        code,result = call("run","--confirm",review["confirm"])
        self.assertEqual(code,0,result)
        self.assertEqual(result["export"]["statuses"],{"image_verified":3})

    def test_private_folder_audit(self):
        import zipfile
        from folder_check import audit
        source = self.root/"folder"
        source.mkdir()
        (source/"empty").touch()
        (source/"unknown").write_bytes(b"unknown")
        archive = source/"good.zip"
        with zipfile.ZipFile(archive,"x") as z:
            z.writestr("data.txt",b"synthetic payload")
        (source/"bad.zip").write_bytes(archive.read_bytes().replace(b"payload",b"corrupt"))
        with self.assertRaisesRegex(Stop,"inside_input"):
            audit(source,source/"out")
        counts = audit(source,self.root/"audit")
        self.assertEqual(dict(counts),dict(empty=1,unknown=1,passed=1,suspect=1))

    def test_only_photo(self):
        self.preview = self.project.preview(matches(self.data,"사진"))
        result = self.run_pass()
        self.assertEqual(result["new_source_bytes"],25*512)
        self.assertEqual(self.project.rows["NOTES.TXT"]["missing_bytes"],len(self.data["NOTES.TXT"]))


if __name__=="__main__":
    unittest.main()
