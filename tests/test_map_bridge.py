import os
from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / ".agents" / "skills" / "media-recovery" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from device import Stop
from files import Image
from map_bridge import review_map, write_coverage
from triage import read_map


class MapBridgeTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        private = Path(directory.name)
        self.image = private / "synthetic.img"
        self.image.write_bytes(b"\x00" * 4096)
        self.source = private / "source.log"
        self.output = private / "reviewed.map"

    def test_statuses_gaps_and_unaligned_edges(self):
        self.source.write_bytes(b"\xef\xbb\xbf# Exported ddrescue map\r\n0x200 * 2\r\n"
                                b"0 256 +\n256 256 + # adjacent successful data\n"
                                b"512 511 +\n1024 512 -\n1536 512 *\n2048 512 /\n"
                                b"3072 512 ?\n")
        review = review_map(self.image, self.source, 512)
        self.assertEqual(review.summary(), dict(image_size=4096, unit=512, source_offset=0,
                                               image_offset=0, covered_bytes=512, bad_bytes=512,
                                               deferred_bytes=1024, unknown_bytes=2048,
                                               uncovered_bytes=3584, outside_bytes=0))
        self.assertFalse(self.output.exists())
        write_coverage(review, self.output)
        with ExitStack() as stack:
            offline = Image(stack, self.image, self.output, 512)
            self.assertEqual(list(offline.good.edges), [0, 512])
        counts = read_map(self.output)["states_bytes"]
        self.assertEqual([counts[x] for x in ("non_trimmed", "non_scraped", "bad")], [512] * 3)
        self.assertNotIn(b"Exported", self.output.read_bytes())

    def test_partition_and_output_offsets_clip_to_copied_window(self):
        self.image.write_bytes(b"\x00" * (4 * 4096))
        self.source.write_text("0 +\n0x0000 0x3000 +\n0x3000 0x1000 -\n0x4000 0x2000 +\n")
        review = review_map(self.image, self.source, 4096, 0x2000, 0x1000)
        self.assertEqual(review.covered_bytes, 8192)
        self.assertEqual(review.unknown_bytes, 4096)
        self.assertEqual(review.bad_bytes, 4096)
        self.assertEqual(review.outside_bytes, 3 * 4096)
        write_coverage(review, self.output)
        with ExitStack() as stack:
            offline = Image(stack, self.image, self.output, 4096)
            self.assertEqual(list(offline.good.edges), [0x1000, 0x2000, 0x3000, 0x4000])

    def test_incomplete_mixed_sector_is_unknown(self):
        self.source.write_text("0 ? 1\n0 1024 +\n1024 3072 -\n")
        review = review_map(self.image, self.source, 4096)
        self.assertEqual(review.unknown_bytes, 4096)
        self.assertEqual(review.covered_bytes + review.bad_bytes, 0)

    def test_rejects_unordered_overlapping_and_unrecognized_maps(self):
        for source, code in (
                ("0 + 1\n512 512 +\n0 512 +\n", "invalid_external_map"),
                ("0 + 1\n0 512 -\n256 512 +\n", "invalid_external_map"),
                ("# GNU ddrescue domain only (-m)\n0 ? 1\n0 4096 +\n", "external_domain_map"),
                ("# windows-v1 whatever\n0 ? 1\n0 4096 +\n", "unsupported_external_map"),
                ("{\"intervals\":[[0,4096,\"+\"]]}", "invalid_external_map"),
                ("0 ? 1\n9223372036854775807 1 +\n", "invalid_external_map"),
                ("0 ? 1\n0 0 +\n", "invalid_external_map")):
            with self.subTest(code=code, source=source):
                self.source.write_text(source)
                with self.assertRaisesRegex(Stop, code):
                    review_map(self.image, self.source, 512)

    def test_rejects_misaligned_offsets_and_geometry(self):
        for unit, source, image in ((512, 1, 0), (512, 0, 1), (512, -512, 0),
                                    (4096, 0, 4096), (1024, 0, 0)):
            with self.subTest(unit=unit, source=source, image=image):
                with self.assertRaisesRegex(Stop, "invalid_map_geometry"):
                    review_map(self.image, self.source, unit, source, image)

    def test_save_requires_unchanged_inputs_and_exclusive_destination(self):
        self.source.write_text("0 ? 1\n0 512 +\n")
        review = review_map(self.image, self.source, 512)
        self.output.write_text("existing")
        with self.assertRaises(FileExistsError):
            write_coverage(review, self.output)
        self.assertEqual(self.output.read_text(), "existing")
        self.output.unlink()
        self.source.write_text("0 ? 1\n0 512 -\n")
        with self.assertRaisesRegex(Stop, "changed_external_map"):
            write_coverage(review, self.output)
        review = review_map(self.image, self.source, 512)
        info = self.image.stat()
        os.utime(self.image, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
        with self.assertRaisesRegex(Stop, "changed_source"):
            write_coverage(review, self.output)
        self.assertFalse(self.output.exists())

    def test_cli_keeps_aggregate_preview_separate_from_explicit_write(self):
        self.source.write_text("# private source description\n0 ? 1\n0 512 +\n")
        command = [sys.executable, "-B", str(SCRIPTS / "map_bridge.py"), str(self.image), str(self.source)]
        preview = subprocess.run(command, capture_output=True, text=True, check=True)
        self.assertIn('"covered_bytes": 512', preview.stdout)
        self.assertNotIn("private", preview.stdout)
        write = command + ["--output", str(self.output)]
        denied = subprocess.run(write, capture_output=True, text=True, check=False)
        self.assertEqual(denied.returncode, 2)
        self.assertFalse(self.output.exists())
        subprocess.run(write + ["--accept-progress"], capture_output=True, text=True, check=True)
        self.assertTrue(self.output.exists())
