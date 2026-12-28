"""Offline project snapshots. Loading a manifest never follows its input paths."""
from dataclasses import dataclass
from pathlib import Path
import os

from device import guard, MIB
import files
import history
from rescue import digest, encode
from triage import check, read_json

FIELDS = ("image", "table", "copies", "prior", "patch", "exclude", "hashes",
          "extraction_log", "copy_log")
DIRS = {"copies","prior","patch"}
READY = {"image_verified","unrecorded_verified","map_covered"}
SAVED = {"saved_verified","saved_matches_image"}
CONFLICT = {"image_conflict","hash_conflict","export_conflict"}
READ = {"pending","refine"}


def local(value):
    guard(isinstance(value,str) and value and all(c.isprintable() for c in value), "bad_path")
    p = Path(value)
    guard(p.is_absolute() and ".." not in p.parts and not value.startswith(("//","\\\\")),
          "bad_path")
    if os.name == "nt":
        guard(len(p.drive)==2 and p.drive[1]==":" and p.drive[0].isalpha()
              and ":" not in value[2:], "bad_path")
    return p


def config(values, unit, offset):
    guard(isinstance(values,dict) and {"image","table"} <= values.keys() <= set(FIELDS),
          "invalid_project")
    guard(type(unit) is int and unit in (512,4096) and
          (offset is None or (type(offset) is int and offset>=0 and not offset%unit)),
          "bad_geometry")
    return {k:local(v) for k,v in values.items()}


def load(path):
    doc = read_json(local(str(path)))
    guard(isinstance(doc,dict) and doc.get("version")=="media-project-1","invalid_project")
    config(doc["inputs"],doc["unit"],doc["offset"])
    names = doc["selection"]
    guard(isinstance(names,list) and all(isinstance(n,str) and n for n in names)
          and len(names)==len(set(names)),"invalid_project")
    old = doc.get("read_bytes")
    guard(old is None or (type(old) is int and 0 <= old < 1<<64),"invalid_project")
    return doc


def stamp(paths):
    watch = [(p,k in DIRS) for k,p in paths.items()]
    if "patch" in paths:
        watch.extend((paths["patch"]/f,False) for f in ("progress.map","recovered.img"))
    if "prior" in paths:
        watch.append((paths["prior"]/"index.json",False))
    result = []
    for p,isdir in watch:
        s = check(p,directory=isdir)
        result.append((s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns))
    return tuple(result)


def visible(rows, selected, folder="", query="", mode="all"):
    prefix = folder+"/" if folder else ""
    query = query.casefold().strip()
    result = []
    for name,row in rows.items():
        if not name.startswith(prefix) or query not in name.casefold():
            continue
        status = row["status"]
        if (mode=="all" or (mode=="selected" and name in selected)
                or (mode=="missing" and row.get("missing_bytes",0))
                or (mode=="ready" and status in READY|{"covered"})
                or (mode=="saved" and status in SAVED)
                or (mode=="read" and status in READ)
                or (mode=="held" and (status=="held" or row.get("bytes",{}).get("hold")))
                or (mode=="review" and (status in CONFLICT|{"unverified_copy","ambiguous",
                    "not_found","unreadable_stream"} or
                    set(row.get("copy_checks",[])) & (history.copy_checks.STRONG|{"fill_suspect"})))):
            result.append(name)
    return result


@dataclass
class Preview:
    names: tuple
    report: dict
    share: dict
    plan: dict | None
    complete_only: bool = False


class Project:
    def __init__(self, values, unit=512, offset=None, paired=False, baseline=None):
        paths = config(values,unit,offset)
        guard(("patch" in paths)==paired, "check_pair")
        self.paths, self.unit, self.offset = paths, unit, offset
        self.original = stamp(paths)
        self.base_stamp = digest(encode(stamp({k:paths[k] for k in ("image","table")})))
        if baseline and baseline.get("base_stamp"):
            guard(self.base_stamp==baseline["base_stamp"] and unit==baseline["unit"]
                  and offset==baseline["offset"],"base_mismatch")
        self.base_id = digest(encode([self.base_stamp,unit,offset,history.checksum(paths["table"])]))
        if baseline and baseline.get("base_id"):
            guard(self.base_id==baseline["base_id"],"base_mismatch")
        self.bound = False
        if paired:
            with (paths["patch"]/"progress.map").open("rb") as stream:
                fields = stream.readline(4096).split()
            tags = [f for f in fields if f.startswith(b"base=")]
            guard(not tags or tags==[("base="+self.base_id).encode()],"base_mismatch")
            self.bound = bool(tags)
        index = files.recover(paths["image"],None,table=paths["table"],unit=unit,
                              offset=offset,catalog=True,patch=paths.get("patch"),paired=paired,
                              map_index=True)
        self.map = index["map"]
        self.rows = {row["name"]:row for row in index["files"]}
        self.summary = index["summary"]
        self.fresh()

    def fresh(self):
        guard(self.original==stamp(self.paths),"changed_project")

    def preview(self, selected, complete_only=False):
        return self.analyze(selected,None,complete_only)

    def extract_pieces(self, out, preview):
        """Private P2 bundle from this image and its reviewed patch only."""
        out = local(str(out))
        guard(not any(out==p or p in out.parents for p in self.paths.values()),"inside_input")
        guard(not out.exists(),"existing_output")
        guard(preview and preview==self.preview(preview.names,preview.complete_only),"stale_review")
        return files.recover(self.paths["image"],out,table=self.paths["table"],
                             targets=list(preview.names),unit=self.unit,offset=self.offset,
                             patch=self.paths.get("patch"),paired="patch" in self.paths)

    def export(self, out, preview):
        out = local(str(out))
        guard(not any(out==p or p in out.parents for p in self.paths.values()),"inside_input")
        guard(not out.exists(),"existing_output")
        guard(preview and preview==self.preview(preview.names,preview.complete_only),"stale_review")
        return self.analyze(preview.names,out,preview.complete_only)

    def analyze(self, selected, out, complete_only):
        self.fresh()
        guard(selected and all(n in self.rows and self.rows[n]["status"]!="ambiguous"
                               for n in selected),"invalid_selection")
        names = tuple(sorted(selected))
        opts = {k:p for k,p in self.paths.items() if k not in ("image","table","hashes")}
        hashes = read_json(self.paths["hashes"]) if "hashes" in self.paths else None
        result = history.analyze(
            self.paths["image"],self.paths["table"],out,list(names),unit=self.unit,export=out is not None,
            offset=self.offset,complete_only=complete_only,paired="patch" in opts,hashes=hashes,**opts)
        self.fresh()
        return Preview(names,*result,complete_only) if out is None else result

    def change_since(self, doc, preview):
        """Proposals for the same selection and base only. Never use this to authorize reads."""
        if not doc or doc.get("read_bytes") is None:
            return None
        if (doc["selection"] != list(preview.names) or doc["unit"]!=self.unit
                or doc["offset"]!=self.offset or doc.get("base_stamp")!=self.base_stamp):
            return None
        old = {k:Path(v) for k,v in doc["inputs"].items() if k!="patch"}
        if old != {k:v for k,v in self.paths.items() if k!="patch"}:
            return None
        s = preview.report["summary"]
        return s["sweep_bytes"]+s["refine_bytes"]-doc["read_bytes"]

    def save(self, out, selected, preview):
        """Recompute and compare the selected work before creating an immutable snapshot."""
        out = local(str(out))
        guard(not any(out==p or p in out.parents for p in self.paths.values()),"inside_input")
        check(out.parent,directory=True)
        guard(not out.exists(),"existing_output")
        names = sorted(selected)
        guard(len(encode(names)) <= 8*MIB,"selection_limit")
        if preview is not None:
            guard(tuple(names)==preview.names and preview==self.preview(names,preview.complete_only),"stale_review")
        else:
            guard(not names,"review_required")
        self.fresh()
        doc = dict(version="media-project-1",inputs={k:str(p) for k,p in self.paths.items()},
                   unit=self.unit,offset=self.offset,selection=names)
        doc["base_stamp"] = self.base_stamp
        doc["base_id"] = self.base_id
        if preview:
            s = preview.report["summary"]
            doc["complete_only"] = preview.complete_only
            doc["read_bytes"] = s["sweep_bytes"]+s["refine_bytes"]
        data = encode(doc)
        guard(len(data)<=8*MIB,"selection_limit")
        files.new_output(out)
        with (out/"wanted.json").open("xb") as f:
            f.write(encode(names))
        if preview:
            files.write_json(out/"report.json",preview.report)
            files.write_json(out/"share.json",preview.share)
            if preview.plan:
                history.write_domain(out,preview.plan)
                with (out/"resume.json").open("xb") as f:
                    f.write(encode(preview.plan))
        # Only a completed snapshot has a project manifest.
        with (out/"project.json").open("xb") as f:
            f.write(data)
        return len(names)
