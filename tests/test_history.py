"""Synthetic P3 cases. No host storage discovery."""
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tools"))
from recovery_lab import make_volume
import history
import records
import windows
from device import Stop

START = "[*] 실제 파일 직접 추출 및 포렌식 복구 시작"
PROGRESS = "[추출 진행] 정상파일: {}개 | 휴지통복구: 1개 | 영구삭제포렌식: 0개"


class History(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.image = Path(tmp.name)/"test.img"
        cls.raw, cls.items = make_volume(cls.image)
        cls.size = len(cls.raw)
        cls.hashes = {"SPLIT.BIN":hashlib.sha256(cls.items[2][-1]).hexdigest()}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root/"plan"
        self.table = self.root/"map.json"
        self.a = 24000*512
        self.manifest = dict(disk_size=self.size,stats=dict(rescued_bytes=self.size-512,
                             untested_bytes=512,skipped_bytes=0,bad_bytes=0),
                             intervals=[[0,self.a,"+"],[self.a,self.a+512,"?"],
                                        [self.a+512,self.size,"+"]])
        self.write("map.json",self.manifest)

    def write(self,name,data):
        path = self.root/name
        path.write_text(data if isinstance(data,str) else json.dumps(data),encoding="utf-8")
        return path

    def run_case(self,**kwargs):
        return history.analyze(self.image,self.table,self.out,["SPLIT.BIN"],**kwargs)

    def test_stale_map_content_salvaged_by_hash(self):
        os.utime(self.table,(1_000_000,1_000_000))
        r = self.run_case(hashes=self.hashes,export=True)
        self.assertEqual(r["statuses"],{"unrecorded_verified":1})
        self.assertIn("image_newer_than_map",r["warnings"])
        self.assertEqual((self.out/"00000000.bin").read_bytes(),self.items[2][-1])
        self.assertFalse((self.out/"resume.json").exists())

    def test_sessions_not_summed(self):
        log = self.write("extract.log","\n".join([START,PROGRESS.format("1,000"),
                         PROGRESS.format("2"),START,"[!] 파일 클러스터 읽기 오류"]))
        summary = records.extraction(log)
        self.assertEqual(len(summary["sessions"]),2)
        self.assertTrue(summary["sessions"][0]["regressed"])
        self.assertIsNone(summary["latest_counts"])
        self.assertIn("missing_snapshot",self.run_case(extraction_log=log)["warnings"])

    def test_copy_log_and_partial_event(self):
        self.manifest["errors"] = [dict(offset=self.a-512,length=1024)]
        self.write("map.json",self.manifest)
        log = self.write("copy.jsonl","\n".join(json.dumps(x) for x in [
            dict(event="start",disk_size=self.size),dict(event="checkpoint",rescued_bytes=5120),
            dict(event="checkpoint",rescued_bytes=512),dict(event="disconnect"),
            dict(event="start",disk_size=self.size)]))
        r = self.run_case(copy_log=log)
        self.assertIn("copy_regression",r["warnings"])
        data = json.loads((self.out/"report.json").read_text())
        self.assertEqual(data["map"]["event_coverage"],{"mixed":1})
        self.assertEqual(data["copy"]["latest_vs_map"],"unknown")

    def test_repeated_copy_summaries(self):
        log = self.write("summary.jsonl","\n".join(json.dumps(dict(status="partial",
                         total_bytes=self.size,finished_bytes=n)) for n in (512,self.size-512)))
        summary = records.copying(log,self.size,windows.Spans([(0,self.size-512)]))
        self.assertEqual(summary["latest_vs_map"],"same")
        self.assertEqual(len(summary["sessions"]),2)

    def test_unverified_copy_not_success(self):
        old = self.root/"saved"
        old.mkdir()
        original = self.items[2][-1]
        (old/"SPLIT.BIN").write_bytes(original[:1024]+bytes(512)+original[1536:])
        self.assertEqual(self.run_case(copies=old)["statuses"],{"unverified_copy":1})
        self.assertFalse((self.out/"resume.json").exists())

    def test_copy_differs_in_known_piece(self):
        old = self.root/"saved"
        old.mkdir()
        (old/"SPLIT.BIN").write_bytes(bytes(len(self.items[2][-1])))
        self.assertEqual(self.run_case(copies=old)["statuses"],{"pending":1})

    def test_partial_exclusion_rounded_out(self):
        exclude = self.write("exclude.json",dict(unit="bytes",bad_intervals=[[self.a+5,self.a+10]]))
        r = self.run_case(exclude=exclude)
        self.assertEqual((r["held_bytes"],r["sweep_bytes"]),(512,0))

    def test_malformed_records_fail_closed(self):
        invalid = [
          {"intervals":[[0,self.size,"+"]]}, {"error_events":[dict(offset=-1,length=512)]},
          {"unit":"sectors"}, {"errors":[dict(offset=0,length=512,unit="sectors")]},
          {"intervals":[[0,self.a,"+"],[self.a+1,self.size,"?"]]},
          {"disk_size":self.size+1}]
        for change in invalid:
            with self.subTest(change=change), self.assertRaises((ValueError,Stop)):
                self.write("map.json",{**self.manifest,**change})
                self.run_case()
            self.assertFalse(self.out.exists())

    def test_wrong_exclusions(self):
        for data in (dict(bad_rnums=[500]),dict(bad_intervals=[[1,2]]),
                     dict(unit="bytes",bad_intervals=[[4,2]]),dict(unknown=[])):
            with self.assertRaises(Stop):
                self.run_case(exclude=self.write("exclude.json",data))

    def test_plan_integrity_and_geometry(self):
        self.run_case()
        path = self.out/"resume.json"
        disk = SimpleNamespace(unit=512,size=self.size)
        spans = history.reviewed_ranges(path,disk,False,False)
        self.assertEqual(spans.edges,[self.a,self.a+512])
        with self.assertRaises(Stop):
            history.reviewed_ranges(path,disk,True,False)
        with self.assertRaises(Stop):
            history.reviewed_ranges(path,SimpleNamespace(unit=4096,size=self.size),False,False)
        value = json.loads(path.read_text())
        value["plan"]["sweep"] = [[[0,512]]]
        path.write_text(json.dumps(value))
        with self.assertRaisesRegex(Stop,"invalid_plan"):
            history.reviewed_ranges(path,disk,False,False)

    def test_private_cli_and_conflicts(self):
        canary = "DO_NOT_SHARE"
        targets = self.write("names.json",["SPLIT.BIN",canary,"NOTES.TXT"])
        hashes = self.write("hashes.json",{"NOTES.TXT":"0"*64})
        log = self.write("extraction.log",START+"\n[!] 파일 클러스터 읽기 오류 "+canary)
        cmd = [sys.executable,"-B",ROOT/".agents/skills/media-recovery/scripts/history.py",
               self.image,self.out,"--map",self.table,"--select",targets,"--hashes",hashes,
               "--extraction-log",log]
        p = subprocess.run(cmd,capture_output=True)
        self.assertEqual(p.returncode,1)
        self.assertEqual(json.loads(p.stdout)["statuses"],dict(pending=1,not_found=1,hash_conflict=1))
        for artifact in (p.stdout+p.stderr,(self.out/"share.json").read_bytes(),
                         (self.out/"resume.json").read_bytes()):
            for secret in (canary,"SPLIT.BIN",str(self.root),"0"*64):
                self.assertNotIn(secret.encode(),artifact)
        self.assertTrue(all(type(x) is bool for x in json.loads((self.out/"share.json").read_text()).values()))
        self.table.write_text(canary)
        p = subprocess.run(cmd,capture_output=True)
        self.assertEqual(p.returncode,2)
        self.assertNotIn(canary.encode(),p.stdout+p.stderr)

    def test_no_path_escape_or_overwrite(self):
        prior = self.root/"prior"
        prior.mkdir()
        self.write("prior/index.json",dict(files=[dict(name="SPLIT.BIN", status="covered",
                                                      output="../elsewhere")]))
        with self.assertRaises(Stop):
            self.run_case(prior=prior)
        with self.assertRaises(Stop):
            history.analyze(self.image,self.table,self.out,["../outside"],copies=prior)
        self.run_case()
        with self.assertRaises(FileExistsError):
            self.run_case()
