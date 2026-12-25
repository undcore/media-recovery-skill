"""P3.5. Reconcile copies and records offline. Only windows.py performs device reads."""
from bisect import bisect_right
from collections import Counter
from contextlib import ExitStack
from copy import copy
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from device import MIB, Stop, guard
import copy_checks
import files
from ntfs_streams import Packed
import records
from rescue import digest, encode, identity
from triage import Parser, check, inventory, read_json
from windows import Spans, range_groups


def checksum(path):
    check(path)
    with path.open("rb") as f:
        before = identity(f, source=True)
        h = hashlib.sha256()
        while block := f.read(MIB):
            h.update(block)
        guard(before == identity(f, source=True), "input_changed")
        return h.hexdigest()


def candidate_view(image):
    """Expose unconfirmed bytes only for comparison against a trusted whole-file digest."""
    view = copy(image)
    view.good = Spans([(0,image.size)])
    edges = image.base.edges + image.good.edges
    points = sorted({0, image.size, *edges})
    view.base = Spans((a,b) for a,b in zip(points,points[1:])
                      if image.base.contains(a) or not image.good.contains(a))
    return view


def logical_hash(view, entry):
    h = hashlib.sha256()
    if entry.inline is not None:
        h.update(entry.inline)
    for a,n in entry.runs:
        for j in range(0,n,MIB):
            pos = a+j if isinstance(a,int) else a
            h.update(files.materialize(view, pos, min(n-j,MIB)))
    return h.hexdigest()


def copy_evidence(image, entry, path, unit):
    """Inspect a saved file without treating internal consistency as proof of identity."""
    if check(path).st_size != entry.size:
        return "size_mismatch"
    with path.open("rb") as f:
        before = identity(f, source=True)
        offset = 0
        matched = True
        parts = list(files.segments(image, entry))
        for pos,n,ok in parts:
            if ok:
                f.seek(offset)
                for rel in range(0,n,MIB):
                    start = pos+rel if isinstance(pos,int) else pos
                    block = files.materialize(image,start,min(MIB,n-rel))
                    if f.read(len(block)) != block:
                        matched = False
                        break
            if not matched:
                break
            offset += n
        result = "covered_mismatch"
        if matched:
            result = copy_checks.embedded(f, entry.size)
            if result == "unchecked" and copy_checks.fill_at_gap(f, parts, unit):
                result = "fill_suspect"
        guard(before == identity(f, source=True), "input_changed")
        return result


def previous(copies, prior, names):
    """Look only at explicitly selected relative paths and numbered P2 outputs."""
    paths = {}
    stats = None
    if copies:
        stats = inventory(copies, False)
        for name in names:
            parts = name.split("/")
            guard(all(p not in ("", ".", "..") and not any(c in p for c in "\\:\0")
                      for p in parts), "unsafe_relative_name")
            item = copies.joinpath(*parts)
            try:
                check(item)
            except FileNotFoundError:
                continue
            paths.setdefault(name, []).append(item)
    if prior:
        check(prior,directory=True)
        for row in read_json(prior/"index.json")["files"]:
            if row["name"] not in names or row.get("status") != "covered":
                continue
            if "output" not in row:
                continue
            guard(re.fullmatch(r"[0-9]{8}\.bin", row["output"]), "unsafe_index")
            item = prior/row["output"]
            try:
                check(item)
            except FileNotFoundError:
                continue
            paths.setdefault(row["name"], []).append(item)
    return paths, stats


def classify(image, raw, item, copies, expected, row, unit, retry_fill):
    same_size = [p for p in copies if check(p).st_size == item.size]
    if expected and any(checksum(p) == expected for p in same_size):
        return "saved_verified", [], None
    gaps = list(files.physical_gaps(image, item))
    if not gaps:
        if copies and not same_size and not expected:
            row["copy_checks"] = ["size_mismatch"]*len(copies)
        if expected or same_size or any(isinstance(a,Packed) for a,n in item.runs):
            actual = logical_hash(image, item)
            if expected and actual != expected:
                return "hash_conflict", [], None
            matches = [checksum(p) == actual for p in same_size]
            if copies and not expected:
                row["copy_checks"] = ["matches_image" if match else "covered_mismatch"
                                      for match in matches] + ["size_mismatch"]*(len(copies)-len(matches))
            if any(matches):
                # Two identical copies can share the same damaged payload.
                match = same_size[matches.index(True)]
                with match.open("rb") as f:
                    stamp = identity(f,source=True)
                    result = copy_checks.embedded(f,item.size)
                    guard(stamp == identity(f,source=True), "input_changed")
                row["image_check"] = result
                if result in copy_checks.STRONG:
                    return "image_conflict", [], None
                return "saved_matches_image", [], None
        return "image_verified" if expected else "map_covered", [], image
    if expected:
        try:
            if logical_hash(raw, item) == expected:
                return "unrecorded_verified", [], raw
        except Stop as exc:
            if str(exc) in ("short_image", "missing_metadata"):
                raise
    elif copies:
        checks = [copy_evidence(image,item,p,unit) for p in copies]
        row["copy_checks"] = checks
        # One plausible alternate copy is enough to defer a new device request.
        if any(c not in copy_checks.STRONG and not (retry_fill and c == "fill_suspect")
               for c in checks):
            return "unverified_copy", [], None
    return "pending", gaps, None


def route(gaps, unit, blocked, refine):
    """Round to physical sectors, partition into disjoint actions, never bridge exclusions."""
    union = Spans((a//unit*unit, (a+n+unit-1)//unit*unit) for a,n in gaps)
    result = {kind:[] for kind in ("sweep","refine","hold")}
    for a,b in files.intervals(union):
        while a < b:
            end = b
            for mask in (blocked,refine):
                i = bisect_right(mask.edges,a)
                if i < len(mask.edges):
                    end = min(end,mask.edges[i])
            kind = "hold" if blocked.contains(a) else "refine" if refine.contains(a) else "sweep"
            result[kind].append([a,end-a])
            a = end
    return result


def write_domain(folder, envelope):
    """Private domain for GNU ddrescue -m. Never use this as an acquisition map."""
    plan = envelope["plan"]
    phase = "sweep" if plan["sweep"] else "refine"
    wanted = range_groups(plan[phase],plan["size"],plan["unit"])
    with (folder/("domain-"+phase+".map")).open("x",encoding="ascii",newline="\n") as f:
        f.write("# GNU ddrescue domain only (-m), never a progress map\n0 ? 1\n")
        end = 0
        for a,b in files.intervals(wanted):
            if a>end:
                f.write(f"{end} {a-end} ?\n")
            f.write(f"{a} {b-a} +\n")
            end = b
        if end<plan["size"]:
            f.write(f"{end} {plan['size']-end} ?\n")


def reviewed_ranges(path, disk, resume, refine):
    return validated_ranges(read_json(path), disk, resume, refine)


def validated_ranges(envelope, disk, resume, refine):
    body = envelope["plan"]
    guard(envelope["checksum"] == digest(encode(body)) and body["version"] == 1, "invalid_plan")
    guard((body["size"],body["unit"]) == (disk.size,disk.unit), "wrong_geometry")
    guard(bool(body["patch"]) == resume and (resume or not refine), "wrong_phase")
    if resume:
        guard(checksum(disk.job/"progress.map") == body["patch"], "stale_patch")
    guard(not refine or not body["sweep"], "finish_sweep_first")
    groups = body["refine" if refine else "sweep"]
    guard(groups, "no_matching_work")
    return range_groups(groups, disk.size, disk.unit)


def analyze(path, table, out, targets, *, unit=512, offset=None, hashes=None, copies=None,
            prior=None, extraction_log=None, copy_log=None, exclude=None, patch=None,
            paired=False, export=False, retry_fill=False, complete_only=False):
    guard(isinstance(targets,list) and targets and all(isinstance(t,str) and t for t in targets)
          and len(targets) == len(set(targets)), "invalid_targets")
    guard(out is not None or not export, "preview_only")
    guard(unit in (512,4096) and (patch is not None) == paired, "check_pair")
    hashes = {} if hashes is None else hashes
    guard(isinstance(hashes,dict) and all(isinstance(h,str) and re.fullmatch("[a-fA-F0-9]{64}",h)
                                          for h in hashes.values()), "invalid_hashes")
    selected = set(targets)
    saved, counts = previous(copies,prior,selected)
    watch = [table] + [p for p in (extraction_log,copy_log,exclude) if p]
    if patch:
        watch.append(patch/"progress.map")
    stamps = [checksum(p) for p in watch]
    warnings = []
    if check(path).st_mtime_ns > check(table).st_mtime_ns:
        warnings.append("image_newer_than_map")
    report = dict(inventory=counts, warnings=warnings, retry_fill=retry_fill)
    if counts and (counts["skipped"] or counts["errors"]):
        warnings.append("incomplete_inventory")
    if extraction_log:
        log = records.extraction(extraction_log)
        report["extraction"] = log
        latest = log["latest_counts"]
        if log["interrupted"]:
            warnings.append("extraction_interrupted")
        if latest is None:
            warnings.append("missing_snapshot")
        elif counts and sum(latest) != counts["files"]:
            warnings.append("inventory_differs")
        if any(s["regressed"] for s in log["sessions"]):
            warnings.append("extraction_regression")
        if log["unknown_lines"]:
            warnings.append("unknown_log_lines")
    with ExitStack() as stack:
        image = files.Image(stack,path,table,unit,patch)
        meta, bad = records.map_info(table,image.size,image.base)
        report["map"] = meta
        if copy_log:
            log = records.copying(copy_log,image.size,image.base)
            report["copy"] = log
            if log["interrupted"]:
                warnings.append("copy_interrupted")
            if log["latest_vs_map"] != "same":
                warnings.append("copy_snapshot_differs")
            if any(s["regressed"] for s in log["sessions"]):
                warnings.append("copy_regression")
        volume = files.locate(image, offset, unit)
        entries = [e for e in volume.scan() if not e.deleted and e.name in selected]
        raw = candidate_view(image)
        by_name = {e.name:e for e in entries}
        frequencies = Counter(e.name for e in entries)
        avoid, ids = records.exclusions(exclude,image.size,unit,volume.fs)
        retry, failed = records.patch_info(patch)
        blocked = Spans(bad+avoid+failed)
        if volume.skipped:
            warnings.append("metadata_skipped")
        plan = dict(version=1,size=image.size,unit=unit,patch=stamps[-1] if patch else None,
                    sweep=[],refine=[])
        rows, held = [], []
        if out is not None:
            files.new_output(out)
        for i,name in enumerate(targets):
            row = dict(name=name)
            rows.append(row)
            if frequencies[name] != 1:
                row["status"] = "ambiguous" if frequencies[name] else "not_found"
                continue
            item = by_name[name]
            expected = hashes.get(name,"").lower()
            row["existing"] = bool(saved.get(name))
            try:
                status, gaps, view = classify(image,raw,item,saved.get(name,[]),expected,
                                              row,unit,retry_fill)
            except Stop as exc:
                if str(exc) in ("short_image","input_changed","missing_metadata"):
                    raise
                row["status"] = "unreadable_stream"
                continue
            if export and view:
                row["missing_bytes"] = 0
                files.extract(view,item,out,i,row,False)
                guard("sha256" in row and (not expected or expected == row["sha256"]), "export_mismatch")
                if not expected:
                    with (out/row["output"]).open("rb") as stream:
                        row["export_check"] = copy_checks.embedded(stream, item.size)
                    if row["export_check"] in copy_checks.STRONG:
                        status = "export_conflict"
            if gaps:
                split = route(gaps,unit,blocked,retry)
                if item.record_number in ids or (complete_only and split["hold"]):
                    split["hold"].extend(split["sweep"]+split["refine"])
                    split["sweep"],split["refine"] = [],[]
                for phase in ("sweep","refine"):
                    if split[phase]:
                        plan[phase].append(split[phase])
                held.extend(split["hold"])
                row["bytes"] = {k:sum(n for _,n in group) for k,group in split.items()}
                status = "pending" if split["sweep"] else "refine" if split["refine"] else "held"
            row["status"] = status
        image.verify()
        guard([checksum(p) for p in watch] == stamps, "records_changed")
        totals = dict(Counter(r["status"] for r in rows))
        def count(groups):
            return Spans((a,a+n) for group in groups for a,n in group).prefix[-1]
        checks = Counter(c for r in rows for c in r.get("copy_checks",[]))
        summary = dict(statuses=totals, copy_checks=dict(checks), warnings=warnings,
                       sweep_bytes=count(plan["sweep"]),
                       refine_bytes=count(plan["refine"]), held_bytes=count([held]))
        report.update(summary=summary, files=rows, fallbacks=volume.fallbacks, held=held)
        if out is not None:
            files.write_json(out/"report.json",report)
        share = dict(needs_review=bool(warnings or set(totals)-{
                         "saved_verified","image_verified",
                         "unrecorded_verified","pending","refine"}),
                     proposed_reads=bool(plan["sweep"] or plan["refine"]), deferred=bool(held),
                     trusted_matches=any(k in totals for k in
                                         ("saved_verified","image_verified","unrecorded_verified")))
        body = None
        if share["proposed_reads"]:
            body = dict(plan=plan,checksum=digest(encode(plan)))
            guard(len(encode(body)) <= 8*MIB, "plan_limit")
        if out is None:
            return report, share, body
        files.write_json(out/"share.json",share)
        if body:
            write_domain(out,body)
            with (out/"resume.json").open("xb") as f:
                f.write(encode(body))
        return summary


def main():
    parser = Parser(prog="history.py",description=__doc__)
    parser.add_argument("image",type=Path)
    parser.add_argument("out",type=Path)
    parser.add_argument("--map",dest="table",type=Path,required=True)
    parser.add_argument("--select",type=Path,required=True)
    for flag in ("hashes","copies","prior","extraction-log","copy-log","exclude","patch"):
        parser.add_argument("--"+flag,type=Path)
    parser.add_argument("--confirm-pair",action="store_true")
    parser.add_argument("--export",action="store_true")
    parser.add_argument("--complete-only",action="store_true",help="Defer files with held gaps")
    parser.add_argument("--retry-fill",action="store_true",
                        help="Include reviewed uniform gaps in the plan. Legitimate padding can match.")
    parser.add_argument("--offset",type=int)
    parser.add_argument("--unit",type=int,choices=(512,4096),default=512)
    a = parser.parse_args()
    try:
        result = analyze(a.image,a.table,a.out,read_json(a.select),unit=a.unit,offset=a.offset,
                         copies=a.copies,prior=a.prior,extraction_log=a.extraction_log,
                         copy_log=a.copy_log,exclude=a.exclude,patch=a.patch,paired=a.confirm_pair,
                         hashes=read_json(a.hashes) if a.hashes else None,export=a.export,
                         retry_fill=a.retry_fill,complete_only=a.complete_only)
        print(json.dumps(result))
        return int(bool(result["warnings"] or set(result["statuses"])-{
            "saved_verified","saved_matches_image","image_verified","unrecorded_verified","map_covered"}))
    except Stop as exc:
        print(json.dumps(dict(stopped=str(exc))),file=sys.stderr)
    except (OSError, ValueError, TypeError, IndexError, KeyError, OverflowError, RecursionError):
        print('{"stopped":"invalid_or_inaccessible_inputs"}',file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
