"""P2. Work only on local regular image copies and explicitly described coverage."""
from bisect import bisect_right
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import sys
from types import SimpleNamespace

from device import MIB, RESERVE, Stop, guard, restore
from rescue import identity
from triage import Parser, check, number, read_json, read_map
from volumes import Volume, u
from ntfs_streams import Packed, decompress
from windows import Spans, legacy


def intervals(spans):
    return zip(spans.edges[::2], spans.edges[1::2])


def coverage(path, stream, size, unit, patch=False):
    guard(check(path).st_size < RESERVE, "map_limit")
    if not patch and path.suffix.lower() == ".json":
        return legacy(read_json(path), size, unit)
    with path.open("rb") as f:
        raw = f.read(RESERVE)
    guard(not raw.startswith(b"# GNU ddrescue domain only"),"domain_is_not_progress")
    if not patch and raw.startswith(b"# p0-v1 "):
        import rescue
        guard(unit == 512 and size <= 1 << 30 and path.name == "progress.map", "p0_limits")
        key = json.loads(raw.split(b"\n", 1)[0][8:])["job"]
        _, marks = rescue.restore(path.parent, stream, key, size//512)
        return Spans((p*512, (p+n)*512) for p, n, s in rescue.intervals(marks) if s == "+")
    head = raw.split(b"\n", 1)[0].split()
    versions = (b"windows-v1", b"windows-v1-legacy", b"p1-v1")
    if len(head) >= 4 and head[0] == b"#" and head[1] in versions:
        guard(not patch or head[1] == versions[0], "fresh_patch_required")
        rows = restore(raw, stream, head[2].decode(), SimpleNamespace(size=size, unit=unit),
                       head[1].decode())
        return Spans((p, p+n) for p, n, state, _ in rows if state == "+")
    guard(not patch and not raw.startswith((b"# p0-", b"# windows-", b"# p1-")),
          "unsupported_map")
    guard(read_map(path)["mapped_bytes"] == size, "map_capacity")
    good, cursor, header = [], 0, False
    for line in raw.decode("utf-8-sig").splitlines():
        fields = line.partition("#")[0].split()
        if not fields:
            continue
        if not header:
            header = True
            continue
        start, n, status = fields
        start, n = number(start), number(n)
        guard(start == cursor and n % unit == 0, "map_alignment")
        cursor += n
        if status == "+":
            good.append((start, cursor))
    guard(cursor == size, "wrong_size")
    return Spans(good)


class Image:
    def __init__(self, stack, path, table, unit, patch=None):
        self.size = check(path).st_size
        guard(self.size and self.size % unit == 0, "bad_size")
        self.stream = stack.enter_context(path.open("rb"))
        self.base = coverage(table, self.stream, self.size, unit) if table else Spans([(0, self.size)])
        self.good = self.base
        self.inputs = [self.stream]
        if patch:
            other = patch / "recovered.img"
            guard(check(other).st_size == self.size and not path.samefile(other), "patch_size")
            self.patch = stack.enter_context(other.open("rb"))
            spans = coverage(patch / "progress.map", self.patch, self.size, unit, True)
            self.good = Spans([*intervals(self.base), *intervals(spans)])
            self.inputs.append(self.patch)
        self.ids = [identity(f, source=True) for f in self.inputs]

    def verify(self):
        guard(self.ids == [identity(f, source=True) for f in self.inputs], "changed_source")

    def split(self, pos, n):
        end = pos+n
        guard(0 <= pos <= end <= self.size, "bounds")
        edges = self.good.edges
        idx = bisect_right(edges, pos)
        while pos < end:
            right = min(edges[idx], end) if idx < len(edges) else end
            yield pos, right-pos, bool(idx % 2)
            pos, idx = right, idx+1

    def read(self, pos, n):
        end, data = pos+n, bytearray()
        guard(0 <= pos <= end <= self.size and self.good.before(end)-self.good.before(pos) == n,
              "missing_metadata")
        while pos < end:
            i = bisect_right(self.base.edges, pos)
            source = self.stream if i % 2 else self.patch
            right = min(end, self.base.edges[i]) if i < len(self.base.edges) else end
            source.seek(pos)
            data.extend(source.read(right-pos))
            pos = right
        guard(len(data) == n, "short_image")
        return bytes(data)


def locate(image, offset, unit):
    if offset is not None:
        guard(0 <= offset < image.size and offset % unit == 0, "bad_offset")
        return Volume(image, offset, image.size-offset)
    boot = image.read(0, 512)
    if (boot[3:11] in (b"NTFS    ", b"EXFAT   ") or
            boot[54:62] == b"FAT16   " or boot[82:90] == b"FAT32   "):
        return Volume(image, 0, image.size)
    parts = [boot[i:i+16] for i in range(446, 510, 16) if boot[i+4]]
    guard(boot[510:] == b"\x55\xaa" and len(parts) == 1 and
          parts[0][4] in (4, 6, 7, 11, 12, 14) and u(parts[0], 8), "specify_partition_offset")
    return Volume(image, u(parts[0], 8)*unit, u(parts[0], 12)*unit)


def segments(image, entry):
    for a, n in entry.runs:
        if a is None:
            yield None, n, True
        elif isinstance(a, Packed):
            yield a, n, all(image.good.before(p+k)-image.good.before(p) == k for p,k in a.parts)
        else:
            yield from image.split(a, n)


def physical_gaps(image, entry):
    for a, n, ok in segments(image, entry):
        if not ok:
            if isinstance(a, Packed):
                for p,k in a.parts:
                    for start,length,covered in image.split(p,k):
                        if not covered:
                            yield [start,length]
            else:
                yield [a,n]


def materialize(image, a, n):
    if a is None:
        return bytes(n)
    if isinstance(a, Packed):
        return decompress(b"".join(image.read(*part) for part in a.parts), n)
    return image.read(a, n)


def extract(image, entry, out, index, row, verify):
    incomplete = bool(row["missing_bytes"])
    suffix = ".partial" if incomplete else ".candidate" if entry.deleted else ".bin"
    target = out / (f"{index:08d}" + suffix)
    h = hashlib.sha256()
    lengths, pos = [], 0
    compressed = any(isinstance(a, Packed) for a,_ in entry.runs)
    # Do not publish a normal file if a later compression unit cannot decode.
    with (tempfile.SpooledTemporaryFile(max_size=MIB, dir=out) if compressed
          else target.open("xb")) as f:
        if entry.inline is not None:
            h.update(entry.inline)
            f.write(entry.inline)
        for a, n, present in segments(image, entry):
            if present:
                if incomplete:
                    lengths.append([pos, n])
                for rel in range(0, n, MIB):
                    try:
                        data = materialize(image, a+rel if isinstance(a, int) else a, min(n-rel, MIB))
                    except Stop as exc:
                        if not isinstance(a, Packed) or str(exc) in ("short_image", "missing_metadata"):
                            raise
                        row["status"] = "invalid_compression"
                        return
                    h.update(data)
                    f.write(data)
            pos += n
        guard(f.tell() == entry.size-row["missing_bytes"], "short_output")
        if compressed:
            f.seek(0)
            with target.open("xb") as dest:
                shutil.copyfileobj(f, dest, MIB)
                dest.flush()
                os.fsync(dest.fileno())
        else:
            f.flush()
            os.fsync(f.fileno())
    row.update(output=target.name, sha256=h.hexdigest())
    if incomplete:
        row["logical_pieces"] = lengths
    elif verify:
        from formats import validate
        row["format"] = validate(target, entry.name)


def recycle(image, entries):
    """Match Windows recycle metadata by directory and exact token. Never use its path for writes."""
    names = {e.name:e for e in entries if not e.deleted}
    matched = {}
    for path, item in names.items():
        parent, _, name = path.rpartition("/")
        if not path.lower().startswith("$recycle.bin/") or not name.startswith("$I"):
            continue
        pair = parent+"/$R"+name[2:]
        if pair not in names or not 26 <= item.size <= 65536:
            continue
        try:
            b = item.inline if item.inline is not None else b"".join(materialize(image, *r) for r in item.runs)
            if u(b, 8, 8) != names[pair].size:
                continue
            version = u(b, 0, 8)
            if version == 2 and 28+u(b, 24)*2 == len(b):
                text = b[28:]
            elif version == 1 and len(b) == 544:
                text = b[24:]
            else:
                continue
            matched[pair] = text.decode("utf-16le").split("\0")[0]
        except (UnicodeError, Stop):
            continue
    return matched


def write_json(path, value):
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=True, indent=2)


def new_output(out):
    check(out.parent, directory=True)
    guard(out.name and out.name != ".." and not out.name.endswith((" ", ".")) and
          ":" not in out.name, "bad_destination")
    out.mkdir(mode=0o700)
    check(out, directory=True)


def recover(path, out, *, table=None, complete=False, targets=None, catalog=False, unit=512,
            offset=None, patch=None, paired=False, deleted=False, verify=False, hashes=None,
            map_index=False):
    guard((table is not None) != complete and unit in (512, 4096), "coverage_required")
    guard((patch is not None) == paired and (not patch or table), "review_patch_pair")
    guard(catalog != (targets is not None), "select_files")
    guard(out is not None or catalog, "catalog_only")
    if hashes is not None:
        guard(not catalog and isinstance(hashes, dict) and hashes and
              all(isinstance(h, str) and re.fullmatch("[A-Fa-f0-9]{64}", h)
                  for h in hashes.values()), "invalid_hashes")
    if not catalog:
        guard(isinstance(targets, list) and targets and all(isinstance(t, str) and t for t in targets)
              and len(set(targets)) == len(targets), "invalid_targets")
    with ExitStack() as stack:
        image = Image(stack, path, table, unit, patch)
        volume = locate(image, offset, unit)
        entries = [e for e in volume.scan() if deleted or not e.deleted]
        counts = Counter(e.name for e in entries)
        by_name = {e.name: e for e in entries}
        names = list(by_name) if catalog else targets
        matched = recycle(image, entries)
        rows, missing = [], []
        if out is not None:
            new_output(out)
        for i, name in enumerate(names):
            if counts[name] != 1:
                rows.append(dict(name=name, status="ambiguous" if counts[name] else "not_found"))
                continue
            item = by_name[name]
            if item.metadata_only:
                rows.append(dict(name=name, status="deleted_name_only"))
                continue
            gaps = list(physical_gaps(image, item))
            left = sum(n for _,n,ok in segments(image, item) if not ok)
            status = "candidate" if item.deleted else "incomplete" if left else "covered"
            row = dict(name=name, size=item.size, status=status, missing_bytes=left,
                       resident=item.inline is not None, extents=len(item.runs))
            if name in matched:
                row["recycle_name_hint"] = matched[name]
            if not catalog:
                if gaps and not item.deleted:
                    missing.append(gaps)
                if not left or left < item.size:
                    extract(image, item, out, i, row, verify)
                    if not left and hashes and name in hashes and "sha256" in row:
                        row["hash_check"] = ("match" if row["sha256"] == hashes[name].lower()
                                             else "mismatch")
            rows.append(row)
        image.verify()
        summary = dict(filesystem=volume.fs, metadata_skipped=volume.skipped, catalog=catalog,
                       fallbacks=volume.fallbacks,
                       status_counts=dict(Counter(r["status"] for r in rows)),
                       format_counts=dict(Counter(r["format"]["check"] for r in rows if "format" in r)),
                       hash_counts=dict(Counter(r["hash_check"] for r in rows if "hash_check" in r)),
                       extension_mismatches=sum(r.get("format", {}).get("extension_matches") is False
                                                for r in rows),
                       targets_with_gaps=len(missing), patch_used=bool(patch))
        if out is None:
            result = dict(summary=summary, files=rows)
            if map_index:
                from sector_map import SectorMap
                result["map"] = SectorMap(image,table,patch,volume,entries,counts,unit)
            return result
        if missing:
            write_json(out / "missing.json", missing)
        write_json(out / "index.json", dict(summary=summary, files=rows))
        return summary


def main():
    p = Parser(prog="files.py", description=__doc__)
    p.add_argument("image", type=Path)
    p.add_argument("out", type=Path)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--catalog", action="store_true")
    mode.add_argument("--select", type=Path)
    mode.add_argument("--carve", nargs=2, type=int, metavar=("START", "LENGTH"))
    coverage_group = p.add_mutually_exclusive_group(required=True)
    coverage_group.add_argument("--map", dest="table", type=Path)
    coverage_group.add_argument("--complete", action="store_true")
    p.add_argument("--unit", type=int, choices=(512, 4096), default=512)
    p.add_argument("--offset", type=int)
    p.add_argument("--patch", type=Path)
    p.add_argument("--confirm-pair", action="store_true")
    p.add_argument("--deleted", action="store_true")
    p.add_argument("--verify", action="store_true")
    p.add_argument("--hashes", type=Path)
    a = p.parse_args()
    try:
        if a.carve:
            from formats import carve
            guard(not (a.patch or a.confirm_pair or a.deleted or a.offset is not None or a.hashes),
                  "carve_base_only")
            with ExitStack() as stack:
                image = Image(stack, a.image, a.table, a.unit)
                new_output(a.out)
                rows = carve(image, a.out, *a.carve, a.verify)
                image.verify()
                write_json(a.out / "index.json", rows)
                print(json.dumps(dict(candidates=len(rows))))
                return 1
        result = recover(a.image, a.out, table=a.table, complete=a.complete,
                         targets=read_json(a.select) if a.select else None, catalog=a.catalog,
                         unit=a.unit, offset=a.offset, patch=a.patch, paired=a.confirm_pair,
                         deleted=a.deleted, verify=a.verify, hashes=read_json(a.hashes) if a.hashes else None)
        print(json.dumps(result))
        return int(bool(set(result["status_counts"])-{"covered"} or
                        "mismatch" in result["hash_counts"] or result["extension_mismatches"] or
                        set(result["format_counts"]) & {"failed", "dependency_missing", "locked"}))
    except Stop as exc:
        print(json.dumps(dict(stopped=str(exc))), file=sys.stderr)
    except (ValueError, OSError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
        print('{"stopped":"check_image_map_or_destination"}', file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
