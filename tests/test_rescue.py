"""Tests on owned synthetic regular files only."""
import errno
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".agents/skills/media-recovery/scripts"
sys.path.insert(0, str(SCRIPTS))
import rescue
import triage


class RescueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.source = self.base / "PRIVATE.img"
        self.truth = random.Random(33).randbytes(1024 * 512)
        self.source.write_bytes(self.truth)
        self.job = self.base / "job"
        self.image = self.job / "recovered.img"
        self.progress = self.job / "progress.map"

    def run_job(self, **options):
        return rescue.run(self.source, self.job, **options)

    def test_skips_first_fault_before_refinement(self):
        profile = {"permanent": [[0, 1]]}
        first = self.run_job(profile=profile, pause_after=2)
        self.assertEqual(first["status"], "paused")
        self.assertEqual(first["finished"], 128)
        self.assertEqual(self.image.read_bytes()[256*512:384*512], self.truth[256*512:384*512])
        self.assertEqual(triage.read_map(self.progress)["states_bytes"]["non_trimmed"], 256*512)
        self.assertEqual(self.run_job(profile=profile, resume=True)["exhausted"], 1)
        self.assertEqual(self.image.read_bytes()[512:], self.truth[512:])
        self.assertEqual(self.source.read_bytes(), self.truth)

    def test_random_fault_sets_and_partial_last_block(self):
        rng = random.Random(8)
        for k in range(12):
            n = rng.randrange(1, 1024)
            data = self.truth[:n*512]
            self.source.write_bytes(data)
            bad = set(rng.sample(range(n), min(k, n)))
            profile = {"permanent": [[lba, 1] for lba in sorted(bad)]}
            job = self.base / str(k)
            result = rescue.run(self.source, job, profile=profile)
            self.assertEqual(result["finished"], n - len(bad))
            self.assertEqual(result["exhausted"], len(bad))
            out = (job / "recovered.img").read_bytes()
            for i in range(n):
                a = slice(i*512, (i+1)*512)
                self.assertEqual(out[a], bytes(512) if i in bad else data[a])

    def test_zero_hole_is_not_success(self):
        self.source.write_bytes(bytes(512))
        result = self.run_job(profile={"permanent": [[0, 1]]}, retries=1)
        self.assertEqual(result["attempts"], 3)  # sweep, isolate, one retry
        self.assertEqual(result["finished"], 0)
        self.assertFalse(triage.read_map(self.progress)["all_mapped_bytes_finished"])

    def test_disconnect_resume_never_reads_completed_sectors(self):
        profile = {"permanent": [[0, 3]], "disconnect_after": 3}
        report = self.run_job(profile=profile)
        self.assertEqual(report["status"], "source_unavailable")
        calls = []
        original = rescue.Reader.read

        def record(reader, pos, count):
            calls.append((pos, count))
            return original(reader, pos, count)

        with patch.object(rescue.Reader, "read", record):
            result = self.run_job(profile=profile, resume=True)
        self.assertEqual(result["finished"], 1021)
        self.assertTrue(calls)
        self.assertTrue(all(pos >= 512 or pos+count <= 256 for pos, count in calls))
        with patch.object(rescue.Reader, "read", side_effect=AssertionError):
            self.assertEqual(self.run_job(profile=profile, resume=True), result)

    def test_retry_budget_survives_multiple_pauses(self):
        self.source.write_bytes(self.truth[:512])
        profile = {"transient": [[0, 3]]}
        for i in range(1, 5):
            report = self.run_job(profile=profile, pause_after=1, resume=i > 1)
            self.assertEqual(report["attempts"], i)
            self.assertEqual(report["status"], "complete" if i == 4 else "paused")
        self.assertEqual(self.image.read_bytes(), self.truth[:512])

    def test_wrong_or_modified_input_is_refused(self):
        self.run_job(pause_after=1)
        other = self.base / "other.img"
        other.write_bytes(self.truth)
        with self.assertRaises(ValueError):
            rescue.run(other, self.job, resume=True)
        previous = self.source.stat().st_mtime
        self.source.write_bytes(bytes(len(self.truth)))
        import os
        os.utime(self.source, (previous+5, previous+5))
        with self.assertRaises(ValueError):
            self.run_job(resume=True)

    def test_wrong_map_and_corruption_are_refused(self):
        self.run_job(pause_after=1)
        genuine = self.progress.read_bytes()
        rescue.run(self.source, self.base / "other")
        for bad in ((self.base / "other/progress.map").read_bytes(), genuine[:-10]):
            self.progress.write_bytes(bad)
            with self.assertRaises(ValueError):
                self.run_job(resume=True)
        self.progress.write_bytes(genuine)
        with self.image.open("r+b") as image:
            image.write(bytes(512))
        with self.assertRaises(ValueError):
            self.run_job(resume=True)

    def test_job_cannot_be_replaced_or_reconfigured(self):
        self.run_job(pause_after=1)
        with self.assertRaises(FileExistsError):
            self.run_job()
        with self.assertRaises(ValueError):
            self.run_job(resume=True, retries=0)
        with self.assertRaises(ValueError):
            self.run_job(resume=True, profile={"permanent": [[0, 1]]})
        self.assertEqual(self.source.read_bytes(), self.truth)

    def test_no_space_preflight(self):
        with patch.object(rescue.shutil, "disk_usage") as usage:
            usage.return_value.free = 0
            with self.assertRaises(ValueError):
                self.run_job()
        self.assertFalse(self.job.exists())

    def test_destination_failure_is_not_a_source_fault(self):
        from unittest.mock import Mock
        image = Mock()
        image.write.side_effect = OSError(errno.ENOSPC, "full")
        reader = Mock()
        reader.read.return_value = b"a"*512
        state = dict(phase="sweep", attempts=0, cursor=0, errors=0)
        marks = bytearray(b"?")
        with self.assertRaises(OSError) as failure:
            rescue.copy_blocks(reader, image, state, marks, None, Mock(), lambda: False)
        self.assertEqual(failure.exception.errno, errno.ENOSPC)
        self.assertEqual(state["errors"], 0)
        self.assertEqual(marks, b"?")

    def test_stop_request_before_next_read(self):
        stops = iter([False, False, True])
        result = self.run_job(stopped=lambda: next(stops))
        self.assertEqual(result["status"], "paused")
        self.assertEqual(result["finished"], 256)
        self.assertEqual(self.run_job(resume=True)["status"], "complete")
        self.assertEqual(self.image.read_bytes(), self.truth)

    def test_failed_checkpoint_preserves_old_map(self):
        self.run_job(pause_after=1)
        original = self.progress.read_bytes()
        with patch.object(rescue.os, "replace", side_effect=OSError(errno.ENOSPC, "full")):
            with self.assertRaises(OSError):
                self.run_job(resume=True)
        self.assertEqual(original, self.progress.read_bytes())
        self.assertEqual(self.run_job(resume=True)["status"], "complete")
        self.assertEqual(self.image.read_bytes(), self.truth)

    def test_bad_parameters_do_not_create_output(self):
        for profile in ({"permanent": [[1023, 2]]}, {"transient": [[0, -1]]}, {"raw": True}):
            with self.assertRaises(ValueError):
                self.run_job(profile=profile)
        with self.assertRaises(ValueError):
            self.run_job(retries=6)
        with self.assertRaises(ValueError):
            rescue.run(self.base, self.job)
        self.source.write_bytes(b"misaligned")
        with self.assertRaises(ValueError):
            self.run_job()
        self.assertFalse(self.job.exists())

    def test_cli_exits_and_privacy(self):
        config = self.base / "faults.json"
        config.write_text('{"permanent":[[3,1]]}', encoding="ascii")
        cmd = [sys.executable, "-B", str(SCRIPTS/"rescue.py"), str(self.source), str(self.job),
               "--faults", str(config)]
        for args, code in [(["--pause-after", "3"], 3), (["--resume"], 1), ([], 2)]:
            run = subprocess.run(cmd+args, capture_output=True, timeout=10)
            self.assertEqual(run.returncode, code, run.stderr)
            self.assertNotIn(b"PRIVATE", run.stdout+run.stderr)
            if code == 1:
                self.assertEqual(json.loads(run.stdout)["exhausted"], 1)
