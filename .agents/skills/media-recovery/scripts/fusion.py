"""Offline reconciliation of compact P2 exports. No device or raw image access."""
from collections import Counter, defaultdict
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from device import MIB, Stop, guard
from files import new_output, write_json
from project import local
from rescue import digest, encode, identity
from triage import Parser, check


def unique(pairs):
    result = dict(pairs)
    guard(len(result)==len(pairs),"duplicate_key")
    return result


def document(path):
    info = check(path)
    guard(info.st_size<=32*MIB,"manifest_limit")
    with path.open("rb") as f:
        guard(os.path.samestat(info,os.fstat(f.fileno())),"changed_input")
        raw = f.read(32*MIB+1)
    guard(len(raw)<=32*MIB,"manifest_limit")
    value = json.loads(raw.decode("utf-8-sig"),object_pairs_hook=unique)
    guard(isinstance(value,dict),"invalid_manifest")
    return value,digest(raw)


def checksum(value):
    return isinstance(value,str) and re.fullmatch("[0-9A-Fa-f]{64}",value)


def safe_name(name):
    return (isinstance(name,str) and name and not any(c in name for c in "\\:\0")
            and all(p not in ("",".","..") for p in name.split("/")))


def layout(row):
    """P2 .partial has concatenated payloads, not a zero-filled logical image."""
    size = row["size"]
    missing = row["missing_bytes"]
    guard(type(size) is int and 0<=size<1<<63 and type(missing) is int
          and 0<=missing<=size,"invalid")
    if row["status"]=="covered":
        guard(missing==0 and "logical_pieces" not in row,"invalid")
        return [(0,size)] if size else []
    guard(missing>0,"invalid")
    if missing==size and "output" not in row:
        guard(not row.get("logical_pieces"),"invalid")
        return []
    pieces = row["logical_pieces"]
    guard(isinstance(pieces,list) and 0<len(pieces)<=200000,"invalid")
    cursor = stored = 0
    for piece in pieces:
        guard(isinstance(piece,list) and len(piece)==2,"invalid")
        start,length = piece
        guard(type(start) is int and type(length) is int and length>0
              and cursor<=start and start+length<=size,"invalid")
        cursor = start+length
        stored += length
    guard(stored==size-missing,"invalid")
    return pieces


def source(stack,folder,row):
    runs = layout(row)
    if not runs and row["size"]:
        return None
    path = folder/row["output"]
    info = check(path)
    guard(info.st_size==row["size"]-row["missing_bytes"] and checksum(row.get("sha256")),"invalid")
    stream = stack.enter_context(path.open("rb"))
    guard(os.path.samestat(info,os.fstat(stream.fileno())),"invalid")
    stamp = identity(stream,source=True)
    h = sha256()
    while data:=stream.read(MIB):
        h.update(data)
    guard(h.hexdigest()==row["sha256"].lower(),"invalid")
    return stream,stamp,runs


def stitch(sources,size,wanted,dest):
    """Sweep logical boundaries. Every overlapping provider must agree."""
    starts = defaultdict(list)
    bounds = {0,size}
    for i,(_,_,runs) in sources.items():
        pos = 0
        for a,n in runs:
            starts[a].append((i,a+n,pos-a))
            bounds.update((a,a+n))
            pos += n
    active = {}
    gaps,conflicts = 0,0
    h = sha256()
    used = Counter()
    edges = sorted(bounds)
    for a,b in zip(edges,edges[1:]):
        active = {i:t for i,t in active.items() if t[0]>a}
        for i,end,delta in starts.get(a,()):
            active[i] = end,delta
        if not active:
            gaps += b-a
            continue
        primary = min(active)
        used[primary] += b-a
        for p in range(a,b,MIB):
            n = min(MIB,b-p)
            block = None
            mismatch = False
            for i,(_,delta) in active.items():
                f = sources[i][0]
                f.seek(p+delta)
                data = f.read(n)
                guard(len(data)==n,"changed_input")
                if block is None:
                    block = data
                elif data!=block:
                    mismatch = True
            if mismatch:
                conflicts += 1
            h.update(block)
            if dest:
                guard(dest.write(block)==n,"short_write")
    status = ("conflict" if conflicts else "incomplete" if gaps else
              "unverified" if not wanted else "hash_mismatch" if h.hexdigest()!=wanted
              else "merged")
    return dict(status=status,missing_bytes=gaps,source_bytes=dict(used),
                conflicting_chunks=conflicts)


def evaluate(rows,wanted,dest=None):
    with ExitStack() as stack:
        sources,sizes,full = {},set(),[]
        try:
            for i,folder,row in rows:
                src = source(stack,folder,row)
                sizes.add(row["size"])
                if src:
                    sources[i] = src
                    if row["status"]=="covered" and row["sha256"].lower()==wanted:
                        full.append(i)
        except (Stop,OSError,ValueError,TypeError,KeyError,OverflowError):
            return dict(status="invalid")
        if full:
            # A directly verified file needs no bytes from any other version.
            i = full[0]
            size = sources[i][0].seek(0,2)
            result = stitch({i:sources[i]},size,wanted,dest)
            guard(result["status"]=="merged","changed_input")
            result["status"] = "verified_copy"
        elif len(sizes)!=1:
            return dict(status="conflict")
        else:
            size = sizes.pop()
            result = stitch(sources,size,wanted,dest)
            if result["status"]=="merged":
                # A complete but wrong copy cannot be repaired by agreement alone.
                guard(len(sources)>=2,"invalid")
        for stream,stamp,_ in sources.values():
            guard(identity(stream,source=True)==stamp,"changed_input")
        return dict(result,size=size)


def inspect(folders,hashes):
    seen,groups,names,stamps = set(),defaultdict(list),set(),[]
    for i,folder in enumerate(folders,1):
        info = check(folder,directory=True)
        seen.add((info.st_dev,info.st_ino))
        guard(len(seen)==i,"duplicate_folder")
        index,stamp = document(folder/"index.json")
        stamps.append(stamp)
        rows = index.get("files")
        guard(isinstance(rows,list),"invalid_manifest")
        labels,paths = set(),set()
        for row in rows:
            guard(isinstance(row,dict) and safe_name(row.get("name")),"invalid_manifest")
            name = row["name"]
            guard(name not in labels,"duplicate_name")
            labels.add(name)
            names.add(name)
            status = row.get("status")
            if status not in ("covered","incomplete"):
                continue
            if "output" in row:
                path = row["output"]
                suffix = "bin" if status=="covered" else "partial"
                guard(isinstance(path,str) and re.fullmatch(r"[0-9]{8}\."+suffix,path)
                      and path not in paths,"invalid_manifest")
                paths.add(path)
            groups[name].append((i,folder,row))
    trusted = {}
    if hashes:
        trusted,stamp = document(hashes)
        guard(trusted and all(safe_name(k) and checksum(v) for k,v in trusted.items()),"invalid_hashes")
        trusted = {k:v.lower() for k,v in trusted.items()}
        stamps.append(stamp)
    guard(names,"empty_manifest")
    files = []
    for name in sorted(names):
        result = evaluate(groups[name],trusted.get(name)) if groups[name] else dict(status="missing")
        files.append(dict(name=name,**result))
    token = digest(encode([list(map(str,folders)),str(hashes),stamps,files]))
    summary = dict(Counter(r["status"] for r in files))
    return dict(summary=summary,files=files,token=token),groups,trusted


def publish(out,review,groups,trusted):
    new_output(out)
    published = []
    with TemporaryDirectory(dir=out) as tmp:
        stage = Path(tmp)
        for i,row in enumerate(review["files"]):
            if row["status"] not in ("verified_copy","merged"):
                continue
            name = row["name"]
            target = stage/f"{i:08d}.bin"
            with target.open("xb") as f:
                new = evaluate(groups[name],trusted[name],f)
                guard(dict(name=name,**new)==row,"changed_input")
                f.flush()
                os.fsync(f.fileno())
            h = sha256()
            with target.open("rb") as f:
                while data:=f.read(MIB):
                    h.update(data)
            guard(h.hexdigest()==trusted[name],"verification_failed")
            row.update(output=target.name,sha256=h.hexdigest())
            published.append(dict(row,status="covered",method=row["status"]))
        for row in published:
            path = out/row["output"]
            # Windows rename refuses existing targets and also works on exFAT.
            if os.name=="nt":
                (stage/path.name).rename(path)
            else:
                os.link(stage/path.name,path)
        write_json(out/"fusion.json",dict(summary=review["summary"],files=review["files"]))
        write_json(out/"index.json",dict(files=published))


def combine(folders,hashes=None,out=None,expected=None):
    """Review 2–8 stable export folders. Export only against trusted original hashes."""
    try:
        guard(isinstance(folders,(list,tuple)) and 2<=len(folders)<=8,"folder_count")
        folders = [local(str(p)) for p in folders]
        hashes = local(str(hashes)) if hashes is not None else None
        if out is not None:
            out = local(str(out))
            guard(hashes and expected,"review_required")
            guard(not any(out==p or p in out.parents for p in folders),"inside_input")
            guard(not out.exists(),"existing_output")
        result,groups,trusted = inspect(folders,hashes)
        if out is not None:
            guard(expected==result["token"],"stale_review")
            publish(out,result,groups,trusted)
        return result
    except (OSError,ValueError,TypeError,KeyError,RecursionError,OverflowError):
        raise Stop("fusion_input_or_output") from None


def main():
    parser = Parser(description=__doc__)
    parser.add_argument("folders",type=Path,nargs="+")
    parser.add_argument("--hashes",type=Path)
    parser.add_argument("--output",type=Path)
    parser.add_argument("--confirm",help="private review token for this exact input set")
    args = parser.parse_args()
    try:
        result = combine(args.folders,args.hashes,args.output,args.confirm)
        print(json.dumps(dict(summary=result["summary"],token=result["token"])))
        return 0
    except Stop as exc:
        print(str(exc),file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
