"""Offline tests using synthetic inputs."""
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".agents/skills/media-recovery/scripts/triage.py"
sys.path.insert(0, str(SCRIPT.parent))
import triage


class OfflineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.d = Path(temp.name).resolve()

    def write(self, name, content):
        path = self.d / name
        path.write_text(content, encoding="utf-8")
        return path

    def cli(self, *args, code=0):
        run = subprocess.run([sys.executable, "-B", str(SCRIPT), *args],
                             capture_output=True, timeout=10)
        self.assertEqual(run.returncode, code, run.stderr)
        for stream in (run.stdout, run.stderr):
            self.assertNotIn(b"PRIVATE", stream)
            self.assertNotIn(str(self.d).encode(), stream)
        if code == 0:
            self.assertFalse(run.stderr)
            return json.loads(run.stdout)
        self.assertFalse(run.stdout)

    def test_same_percentage_different_impact(self):
        for name, covered in [("early", 1), ("late", 3)]:
            example = ROOT / "examples"
            result = self.cli("map", example / (name + ".map"), "--ranges", example / "targets.json")
            self.assertEqual(result["finished_percent_of_map"], 99)
            self.assertEqual(result["targets"], {"covered": covered, "unfinished": 3-covered,
                                                "outside_map": 0})

    def test_local_details_and_partial_coverage(self):
        path = self.write("PRIVATE.map", "# PRIVATE\n0 + 1\n512 1024 +\n1536 512 -\n2048 512 +")
        spans = self.write("ranges.json", "[[[512,512],[2048,512]],[[1500,100]],[[0,1024]]]")
        self.assertNotIn("target_details", self.cli("map", path, "--ranges", spans))
        result = self.cli("map", path, "--ranges", spans, "--details")
        self.assertEqual(result["target_details"], [
            dict(finished_bytes=1024, unfinished_bytes=0, outside_map_bytes=0),
            dict(finished_bytes=36, unfinished_bytes=64, outside_map_bytes=0),
            dict(finished_bytes=512, unfinished_bytes=0, outside_map_bytes=512)])
        self.cli("map", path, "--details", code=2)
        self.cli("map", path, "--ranges", self.write("bad.json", "[[[0,8],[4,8]]]"),
                 "--details", code=2)

    def test_ranges_against_byte_oracle(self):
        rng = random.Random(42)
        for _ in range(100):
            data = {}
            lines = ["0 ? 1"]
            pos = rng.randrange(1, 8)
            for _ in range(12):
                n, status = rng.randint(1, 10), rng.choice("++?*/-")
                lines.append(f"{pos} {n} {status}")
                data.update(dict.fromkeys(range(pos, pos+n), status))
                pos += n
            path = self.write("test.map", "\n".join(lines))
            targets = []
            expected = dict.fromkeys(("outside_map", "unfinished", "covered"), 0)
            for _ in range(20):
                spans = [[rng.randrange(pos+3), rng.randint(1, 6)] for _ in range(rng.randint(1, 3))]
                targets.append(spans)
                states = {data.get(i) for a, n in spans for i in range(a, a+n)}
                expected["outside_map" if None in states else
                         "covered" if states == {"+"} else "unfinished"] += 1
            result = triage.read_map(path, self.write("ranges.json", json.dumps(targets)))
            self.assertEqual(result["targets"], expected)
            self.assertEqual(result["states_bytes"]["finished"], list(data.values()).count("+"))

    def test_bad_maps_fail_closed(self):
        for text in ("", "0 + 1", "0 ? 1\n0 1 +\n2 1 +", "0 + 1\n0 2 +\n1 1 -",
                     "0 + 1\n0 0 +", "0 + 1\n0 2 X", "0 + 1\n0 -1 +", "0 + 1\n0 1 PRIVATE"):
            with self.subTest(text=text):
                self.cli("map", self.write("PRIVATE.map", text), code=2)

    def test_invalid_coordinates(self):
        path = self.write("test.map", "0 + 1\n0 800 +")
        for spans in ([], [[]], [[[True, 2]]], [[[2, 0]]], [[[-2, 1]]], [["PRIVATE"]]):
            with self.assertRaises((ValueError, TypeError)):
                triage.read_map(path, self.write("in.json", json.dumps(spans)))

    def test_map_comments_hidden_and_rounding(self):
        result = self.cli("map", self.write("PRIVATE.map", "# PRIVATE\n0 + 1\n0 99999999 +\n99999999 1 ?"))
        self.assertFalse(result["all_mapped_bytes_finished"])

    def test_summary_invariants(self):
        obj = {"disk_size": 20, "source": "PRIVATE",
               "stats": dict(rescued_bytes=10, untested_bytes=5, skipped_bytes=3, bad_bytes=2)}
        path = self.write("PRIVATE.json", json.dumps(obj))
        self.assertEqual(self.cli("map", path)["finished_percent_of_map"], 50)
        self.cli("map", path, "--ranges", path, code=2)
        for bad in (-1, True, 1.0, 11):
            obj["stats"]["rescued_bytes"] = bad
            self.cli("map", self.write("bad.json", json.dumps(obj)), code=2)

    def test_log_restarts(self):
        result = self.cli("log", ROOT / "examples/events.txt")
        self.assertEqual(result["events"]["starts"], 2)
        self.assertEqual(result["last_line_kind"], "read_errors")
        self.assertEqual(sum(result["last_snapshot"].values()), 12)
        self.assertFalse(result["new_session_since_snapshot"])

    def test_stale_snapshot(self):
        sample = ("[추출 진행] 정상파일: 1,000개 (1 GB) | 휴지통복구: 2개 | 영구삭제포렌식: 0개\n"
                  "[*] 실제 파일 직접 추출 및 포렌식 복구 시작 -> PRIVATE")
        result = self.cli("log", self.write("PRIVATE.log", sample))
        self.assertTrue(result["new_session_since_snapshot"])
        self.assertEqual(result["last_snapshot"]["regular"], 1000)

    def test_no_input_echo(self):
        self.cli("log", self.d / "PRIVATE", code=2)
        self.cli("PRIVATE", "PRIVATE", code=2)
        self.cli("log", self.write("PRIVATE.log", "unrecognized PRIVATE"), code=2)
        self.cli("log", self.write("bad.log", "[추출 진행] PRIVATE"), code=2)
        self.cli("map", self.write("bad.json", "{PRIVATE"), code=2)

    def test_inventory_privacy_headers_and_no_writes(self):
        (self.d / "PRIVATE").mkdir()
        self.write("PRIVATE/x.bak", "%PDF-1.1 PRIVATE")
        self.write("x.PRIVATE", "HWP Document File")
        self.write("empty", "")
        (self.d / "doc.pdf").write_bytes(bytes.fromhex("D0CF11E0A1B11AE1")+b"HWP Document File")
        self.write("late.bak", "x"*65536 + "HWP Document File")

        def snapshot():
            return {p: (p.read_bytes(), p.stat().st_mtime_ns)
                    for p in self.d.rglob("*") if p.is_file()}

        before = snapshot()
        result = self.cli("inventory", self.d, "--headers")
        self.assertEqual(result["files"], 5)
        self.assertEqual(result["empty"], 1)
        self.assertEqual(result["header_hints"]["bak"], {"pdf": 1, "unknown": 1})
        self.assertEqual(result["header_hints"]["other"]["hwp_marker_only"], 1)
        self.assertEqual(result["header_hints"]["pdf"]["ole_hwp_marker"], 1)
        self.assertEqual(snapshot(), before)

    def test_metadata_mode_never_opens_file(self):
        self.write("x", "data")
        with patch.object(Path, "open", side_effect=AssertionError):
            self.assertEqual(triage.inventory(self.d, False)["logical_bytes"], 4)

    def test_partial_read_is_reported(self):
        self.write("x", "data")
        with patch.object(Path, "open", side_effect=PermissionError):
            result = triage.inventory(self.d, True)
        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["files"], 1)

    def test_reparse_boundary(self):
        from types import SimpleNamespace
        entry = SimpleNamespace(stat=lambda **kw: SimpleNamespace(
            st_mode=triage.stat.S_IFDIR, st_file_attributes=triage.stat.FILE_ATTRIBUTE_REPARSE_POINT))
        with patch.object(os, "scandir") as scan:
            scan.return_value.__enter__.return_value = [entry]
            self.assertEqual(triage.inventory(self.d, True)["skipped"], 1)

    def test_link_boundary(self):
        link = self.d / "link"
        target = self.d / "target"
        target.mkdir()
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("No Windows symlink privilege")
            raise
        self.assertEqual(self.cli("inventory", self.d)["skipped"], 1)
        self.cli("inventory", link, code=2)
