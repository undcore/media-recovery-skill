"""Synthetic FAT16, no device discovery. Exercise the same patch format as Windows."""
from contextlib import nullcontext
from pathlib import Path
import json
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from recovery_lab import make_volume
from device import Stop
from live import recover, phase
from meter import Meter
from project import Project
from win_disk import win_error


class LiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = tempfile.TemporaryDirectory()
        cls.addClassCleanup(d.cleanup)
        cls.image = Path(d.name)/"source.img"
        cls.raw,cls.data = make_volume(cls.image)

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder = Path(d.name)
        self.job = self.folder/"patch"
        self.source = self.folder/"source.vhd"
        self.table = self.folder/"table.map"
        self.targets = {16384,16385,24000,24001}
        cursor = 0
        with self.table.open("w") as f:
            f.write("0 ? 1\n")
            for sector in (512,16384,24000):
                pos = sector*512
                f.write(f"{cursor} {pos-cursor} +\n{pos} 1024 ?\n")
                cursor = pos+1024
            f.write(f"{cursor} {len(self.raw)-cursor} +\n")
        self.project = Project(dict(image=str(self.image),table=str(self.table)))
        self.names = ["SPLIT.BIN"]
        self.preview = self.project.preview(self.names)
        self.pause = Event()
        self.key,self.token = "synthetic","review"
        self.size,self.unit = len(self.raw),512
        self.calls = []
        self.io = lambda p,n:self.raw[p:p+n]
        self.probe = self.enterContextCompat(patch("live.WindowsDisk",return_value=self))
        self.enterContextCompat(patch("windows.sparse",side_effect=lambda f,n:f.truncate(n)))

    def enterContextCompat(self,ctx):
        value = ctx.start()
        self.addCleanup(ctx.stop)
        return value

    def connect(self):
        return nullcontext()

    def read(self,p,n):
        self.assertLessEqual(set(range(p//512,(p+n)//512)),self.targets)
        self.calls.append((p,n))
        return self.io(p,n)

    def run_pass(self,**options):
        args = dict(project=self.project,preview=self.preview,vhd=str(self.source),
                    destination=str(self.job),seconds=30,confirmed=True,pause=self.pause,meter=Meter())
        args.update(options)
        self.project,self.preview,result = recover(**args)
        return result

    def test_pause_resume_and_export(self):
        def reader(p,n):
            self.pause.set()
            return self.raw[p:p+n]
        self.io = reader
        m = Meter()
        first = self.run_pass(meter=m)
        self.assertEqual(first["status"],"paused")
        self.assertEqual(m.latest["saved"],1024)
        self.assertEqual(phase(self.preview),(False,1024))
        self.pause.clear()
        second = self.run_pass()
        self.assertTrue(second["pass_complete"])
        self.assertEqual(self.calls,[(16384*512,1024),(24000*512,1024)])
        self.assertIsNone(self.preview.plan)
        out = self.folder/"export"
        self.project.export(out,self.preview)
        self.assertEqual((out/"00000000.bin").read_bytes(),self.data[2][2])
        self.assertEqual(len(json.loads((out/"report.json").read_bytes())["files"]),1)
        with self.assertRaisesRegex(Stop,"existing_output"):
            self.project.export(out,self.preview)

    def test_retry_subdivision_does_not_double_count(self):
        def reader(p,n):
            if p<=24000*512<p+n:
                raise win_error(23)
            return self.raw[p:p+n]
        self.io = reader
        self.run_pass()
        self.assertEqual(phase(self.preview),(True,1024))
        m = Meter()
        last = self.run_pass(meter=m)
        self.assertEqual(last["selected_pending"],512)
        self.assertEqual((m.latest["failed"],m.latest["good"],m.latest["errors"]),(512,512,2))
        self.assertEqual(m.latest["tiles"],(3,1))
        self.assertEqual(self.preview.report["summary"]["held_bytes"],512)
        self.assertIsNone(self.preview.plan)

    def test_no_probe_before_consent_or_on_invalid_selection(self):
        for opts in (dict(confirmed=False),dict(seconds=0),dict(vhd=str(self.image)),
                     dict(destination=str(self.folder)),dict(destination=str(self.image/"patch"))):
            with self.assertRaises(Stop):
                self.run_pass(**opts)
        self.pause.set()
        with self.assertRaisesRegex(Stop,"cancelled"):
            self.run_pass()
        self.probe.assert_not_called()
        self.assertFalse(self.job.exists())

    def test_stale_plan(self):
        self.preview.plan["plan"]["sweep"][0][0][0] = 512
        with self.assertRaisesRegex(Stop,"stale_review"):
            self.run_pass()
        self.probe.assert_not_called()

    def test_wrong_geometry(self):
        self.unit = 4096
        with self.assertRaisesRegex(Stop,"wrong_geometry"):
            self.run_pass()
        self.assertFalse(self.job.exists())

    def test_wrong_disk_after_pause(self):
        def disconnected(p,n):
            raise win_error(1167)
        self.io = disconnected
        self.assertEqual(self.run_pass()["status"],"disconnected")
        self.key = "replacement"
        with self.assertRaisesRegex(Stop,"job_mismatch"):
            self.run_pass()
        self.assertEqual(len(self.calls),1)

    def test_patch_changed(self):
        self.io = lambda p,n:self.pause.set() or self.raw[p:p+n]
        self.run_pass()
        self.pause.clear()
        with (self.job/"recovered.img").open("r+b") as f:
            f.seek(self.calls[0][0])
            f.write(bytes([self.raw[self.calls[0][0]]^255]))
        with self.assertRaises(Stop):
            self.run_pass()
        self.assertEqual(len(self.calls),1)

    def test_write_failure_never_claims_checkpoint(self):
        m = Meter()
        with patch("windows.publish",side_effect=[None,OSError("sync")]) as pub:
            with self.assertRaises(OSError):
                self.run_pass(meter=m)
            self.assertEqual(pub.call_count,2)
        self.assertEqual(m.latest["saved"],0)
        self.assertIsNone(m.result)

    def test_reverse_resume_forward(self):
        self.io = lambda p,n:self.pause.set() or self.raw[p:p+n]
        self.run_pass(reverse=True)
        self.pause.clear()
        self.assertTrue(self.run_pass()["pass_complete"])
        self.assertEqual(self.calls,[(24000*512,1024),(16384*512,1024)])

    def test_pause_after_first_failed_subdivision(self):
        def read(p,n):
            if p==24000*512:
                self.pause.set()
                raise win_error(23)
            return self.raw[p:p+n]
        self.io = read
        self.run_pass()
        self.pause.clear()
        self.assertEqual(self.run_pass()["status"],"paused")
        self.pause.clear()
        self.calls.clear()
        self.run_pass()
        self.assertEqual(self.calls,[(24000*512,512)])
        self.pause.clear()
        self.assertEqual(self.run_pass()["new_source_bytes"],512)

    def test_changed_base_cannot_reuse_patch(self):
        self.run_pass()
        alternate = self.folder/"alternate.img"
        alternate.write_bytes(self.raw)
        with self.assertRaisesRegex(Stop,"base_mismatch"):
            Project(dict(image=str(alternate),table=str(self.table),patch=str(self.job)),paired=True)

    def test_hashless_silent_error_requires_review(self):
        self.io = lambda p,n:bytes([self.raw[p]^1])+self.raw[p+1:p+n]
        self.run_pass()
        self.assertTrue(self.preview.share["needs_review"])
        self.assertFalse(self.preview.share["trusted_matches"])

    def test_domain_is_not_progress(self):
        out = self.folder/"local"
        self.project.save(out,self.names,self.preview)
        with self.assertRaisesRegex(Stop,"domain_is_not_progress"):
            Project(dict(image=str(self.image),table=str(out/"domain-sweep.map")))

    def test_resume_after_budget_expires(self):
        import time
        def read(p,n):
            if p==24000*512:
                if n>512:
                    time.sleep(1.05)
                raise win_error(23)
            return self.raw[p:p+n]
        self.io = read
        self.run_pass()
        self.assertEqual(self.run_pass(seconds=1)["status"],"paused")
        self.calls.clear()
        self.assertEqual(self.run_pass(seconds=1)["new_source_bytes"],512)
        self.assertEqual(self.calls,[(24000*512,512),(24001*512,512)])

    def test_saved_project_rejects_modified_base(self):
        out = self.folder/"snapshot"
        self.project.save(out,self.names,self.preview)
        doc = json.loads((out/"project.json").read_bytes())
        self.table.write_text(self.table.read_text()+"# altered\n")
        with self.assertRaisesRegex(Stop,"base_mismatch"):
            Project(doc["inputs"],baseline=doc)

    def test_cpu_only_callback_is_not_device_wait(self):
        from types import SimpleNamespace
        from windows import Spans
        m = Meter()
        m.start(SimpleNamespace(unit=512),Spans([(0,512)]))
        with patch("meter.thread_time",side_effect=[5.0,5.1]):
            m.read(lambda p,n:sum(range(n)),0,512)
        timing = m.finish()
        self.assertAlmostEqual(timing["read_cpu"],0.1)
        self.assertEqual(timing["native"],0)

    def test_wall_accounting(self):
        result = self.run_pass()
        timing = result["timing"]
        self.assertAlmostEqual(sum(timing[k] for k in
            ("read","space","write","hash","map","flush","sync","other")),timing["wall"])
        self.assertTrue(all(x>=0 for x in timing.values()))
        self.assertNotIn(self.folder.name,json.dumps(result))
        self.assertNotIn(self.names[0],json.dumps(result))
