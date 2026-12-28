"""Synthetic compact P2 evidence for offline file fusion."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".agents/skills/media-recovery/scripts"))
from device import Stop
from fusion import combine


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Fusion(unittest.TestCase):
    name = "archive/items.dat"
    original = b"ABCDEFGHIJKLMNOP"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "export"
        self.hashes = self.write_hashes({self.name: self.original})

    def write_hashes(self, originals):
        path = self.root / "hashes.json"
        path.write_text(json.dumps({name: digest(data) for name, data in originals.items()}),
                        encoding="utf-8")
        return path

    def partial(self, data, pieces, *, name=None):
        return dict(name=self.name if name is None else name, status="incomplete", size=len(data),
                    missing_bytes=len(data) - sum(length for _, length in pieces),
                    logical_pieces=pieces), b"".join(data[start:start + length] for start, length in pieces)

    def full(self, data, *, name=None):
        return dict(name=self.name if name is None else name, status="covered",
                    size=len(data), missing_bytes=0), data

    def folder(self, label, *evidence):
        folder = self.root / label
        folder.mkdir()
        rows = []
        for index, (row, payload) in enumerate(evidence):
            row = row.copy()
            if payload is not None:
                suffix = "bin" if row["status"] == "covered" else "partial"
                output = f"{index:08d}.{suffix}"
                (folder / output).write_bytes(payload)
                row.update(output=output, sha256=digest(payload))
            rows.append(row)
        self.write_index(folder, rows)
        return folder

    @staticmethod
    def write_index(folder, rows):
        summary = dict(catalog=False, status_counts=dict(Counter(row["status"] for row in rows)))
        (folder / "index.json").write_text(json.dumps(dict(summary=summary, files=rows)),
                                          encoding="utf-8")

    @staticmethod
    def rows(folder):
        return json.loads((folder / "index.json").read_text(encoding="utf-8"))["files"]

    def assert_statuses(self, result, statuses):
        rows = result["files"]
        self.assertEqual(len(rows), len(statuses))
        self.assertEqual({row["name"]: row["status"] for row in rows}, statuses)
        self.assertEqual(result["summary"], dict(Counter(statuses.values())))

    def assert_no_payloads(self, result):
        self.assertFalse(any(row.get("output") for row in result["files"]))
        self.assertEqual(list(self.out.rglob("*.bin")), [])

    def assert_invalid(self, folders):
        try:
            preview = combine(folders, self.hashes)
        except Stop:
            self.assertFalse(self.out.exists())
            return
        self.assert_statuses(preview, {self.name: "invalid"})
        try:
            result = combine(folders, self.hashes, self.out, preview["token"])
        except Stop:
            self.assertEqual(list(self.out.rglob("*.bin")), [])
        else:
            self.assert_no_payloads(result)

    def test_compact_pieces_merge_across_misaligned_boundaries(self):
        left = self.folder("left", self.partial(self.original, [[0, 6], [11, 5]]))
        middle = self.folder("middle", self.partial(self.original, [[3, 5], [9, 4]]))
        right = self.folder("right", self.partial(self.original, [[7, 4]]))
        folders = [left, middle, right]
        before = {path: path.read_bytes() for folder in folders for path in folder.iterdir()}

        preview = combine(folders, self.hashes)
        self.assert_statuses(preview, {self.name: "merged"})
        self.assert_no_payloads(preview)
        self.assertFalse(self.out.exists())
        result = combine(folders, self.hashes, self.out, preview["token"])

        self.assert_statuses(result, {self.name: "merged"})
        output = result["files"][0]["output"]
        self.assertRegex(output, r"^[0-9]{8}\.bin$")
        self.assertEqual((self.out / output).read_bytes(), self.original)
        self.assertEqual(list(self.out.rglob("*.bin")), [self.out / output])
        self.assertEqual({path: path.read_bytes() for path in before}, before)

    def test_verified_full_copy_has_priority(self):
        left = self.folder("left", self.partial(self.original, [[0, 10]]))
        changed = self.original[:8] + b"!" + self.original[9:]
        right = self.folder("right", self.partial(changed, [[8, 8]]))
        full = self.folder("full", self.full(self.original))

        preview = combine([left, right, full], self.hashes)
        result = combine([left, right, full], self.hashes, self.out, preview["token"])

        self.assert_statuses(preview, {self.name: "verified_copy"})
        self.assert_statuses(result, {self.name: "verified_copy"})
        output = result["files"][0]["output"]
        self.assertRegex(output, r"^[0-9]{8}\.bin$")
        self.assertEqual((self.out / output).read_bytes(), self.original)
        self.assertEqual(list(self.out.rglob("*.bin")), [self.out / output])

    def test_overlap_and_size_conflicts_are_ineligible(self):
        overlap = self.name
        size = "archive/different-size.dat"
        altered = self.original[:8] + b"!" + self.original[9:]
        hashes = self.write_hashes({overlap: self.original, size: self.original})
        left = self.folder("left", self.partial(self.original, [[0, 10]], name=overlap),
                           self.partial(self.original, [[0, 8]], name=size))
        right = self.folder("right", self.partial(altered, [[8, 8]], name=overlap),
                            self.partial(self.original + b"Q", [[8, 9]], name=size))
        folders = [left, right]

        preview = combine(folders, hashes)
        self.assert_statuses(preview, {overlap: "conflict", size: "conflict"})
        self.assert_no_payloads(combine(folders, hashes, self.out, preview["token"]))

    def test_identical_damaged_copies_cannot_fill_a_zero_byte_gap(self):
        original = b"ABC\0EF"
        hashes = self.write_hashes({self.name: original})
        folders = [self.folder(f"copy-{index}", self.partial(original, [[0, 3], [4, 2]]))
                   for index in range(3)]

        preview = combine(folders, hashes)
        self.assert_statuses(preview, {self.name: "incomplete"})
        self.assert_no_payloads(combine(folders, hashes, self.out, preview["token"]))

    def test_same_name_fragments_from_different_content_fail_final_hash(self):
        left = self.folder("left", self.partial(self.original, [[0, 8]]))
        right = self.folder("right", self.partial(b"abcdefghijklmnop", [[8, 8]]))

        preview = combine([left, right], self.hashes)
        self.assert_statuses(preview, {self.name: "hash_mismatch"})
        self.assert_no_payloads(combine([left, right], self.hashes, self.out, preview["token"]))

    def test_full_coverage_without_trusted_hash_cannot_be_exported(self):
        left = self.folder("left", self.partial(self.original, [[0, 8]]))
        right = self.folder("right", self.partial(self.original, [[8, 8]]))

        preview = combine([left, right])
        self.assert_statuses(preview, {self.name: "unverified"})
        with self.assertRaises(Stop):
            combine([left, right], out=self.out, expected=preview["token"])
        self.assertFalse(self.out.exists())

    def test_not_found_rows_provide_no_evidence(self):
        evidence = (dict(name=self.name, status="not_found"), None)
        left = self.folder("left", evidence)
        right = self.folder("right", evidence)

        preview = combine([left, right], self.hashes)
        self.assert_statuses(preview, {self.name: "missing"})
        self.assert_no_payloads(combine([left, right], self.hashes, self.out, preview["token"]))

    def test_changed_compact_payload_is_invalid_even_with_unchanged_length(self):
        left = self.folder("left", self.partial(self.original, [[0, 8]]))
        right = self.folder("right", self.partial(self.original, [[8, 8]]))
        (right / "00000000.partial").write_bytes(b"not-good")

        self.assert_invalid([left, right])

    def test_impossible_compact_geometry_cannot_publish(self):
        right = self.folder("right", self.partial(self.original, [[8, 8]]))
        invalid_pieces = {
            "negative-start": [[-1, 8]],
            "past-end": [[12, 8]],
            "overlap": [[0, 5], [4, 3]],
            "out-of-order": [[4, 4], [0, 4]],
            "wrong-length": [[0, 7]],
            "boolean-offset": [[False, 8]],
        }
        for label, pieces in invalid_pieces.items():
            with self.subTest(label=label):
                self.out = self.root / (label + "-export")
                left = self.folder(label, self.partial(self.original, [[0, 8]]))
                rows = self.rows(left)
                rows[0]["logical_pieces"] = pieces
                self.write_index(left, rows)
                self.assert_invalid([left, right])

    def test_payload_path_cannot_escape_its_extraction_folder(self):
        left = self.folder("left", self.partial(self.original, [[0, 8]]))
        right = self.folder("right", self.partial(self.original, [[8, 8]]))
        (self.root / "00000000.partial").write_bytes(self.original[:8])
        rows = self.rows(left)
        rows[0]["output"] = "../00000000.partial"
        self.write_index(left, rows)

        self.assert_invalid([left, right])

    def test_export_requires_a_current_preview(self):
        left = self.folder("left", self.partial(self.original, [[0, 8]]))
        right = self.folder("right", self.partial(self.original, [[8, 8]]))
        folders = [left, right]
        preview = combine(folders, self.hashes)

        with self.assertRaises(Stop):
            combine(folders, self.hashes, self.out)
        self.assertFalse(self.out.exists())

        self.write_hashes({self.name: b"changed reference"})
        with self.assertRaises(Stop):
            combine(folders, self.hashes, self.out, preview["token"])
        self.assertFalse(self.out.exists())

    def test_export_rejects_rewritten_index_even_when_plan_is_unchanged(self):
        left = self.folder("left", self.partial(self.original, [[0, 8]]))
        right = self.folder("right", self.partial(self.original, [[8, 8]]))
        folders = [left, right]
        preview = combine(folders, self.hashes)
        index = right / "index.json"
        index.write_bytes(index.read_bytes() + b"\n")

        updated = combine(folders, self.hashes)
        self.assertEqual(updated["files"], preview["files"])
        with self.assertRaises(Stop):
            combine(folders, self.hashes, self.out, preview["token"])
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
