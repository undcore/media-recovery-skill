"""Hosted Windows only. Derive the oracle from raw payload bytes before injecting faults."""
from collections import Counter, defaultdict
from contextlib import ExitStack
import os
from pathlib import Path
import random
import struct
import tempfile
import time
import tkinter as tk
from unittest.mock import patch

from windows_files import formatted, SIZE
from windows_lab import mounted, expect
from windows_history import sha, put
from windows import execute, range_groups
from win_disk import WindowsDisk, win_error, sparse
from explorer import Explorer
from project import Project
from sector_map import plan_spans
from map_window import COLS

B = 512
clock = time.perf_counter


def populate(vhd, fs):
    rng = random.Random(410)
    data = {}
    with formatted(vhd,fs) as drive:
        for i in range(192):
            name = f"그룹 {i//48}/nested/item{i%48:03}.bin"
            file = drive/name
            file.parent.mkdir(parents=True,exist_ok=True)
            data[name] = rng.randbytes(16384+512*(i%12)+64+i)
            file.write_bytes(data[name])
        # Reopen and extend interleaved files so runs need not be contiguous.
        for turn in range(8):
            for i in range(8):
                name = f"large{i}.bin"
                block = rng.randbytes(131072)
                with (drive/name).open("ab",buffering=0) as stream:
                    stream.write(block)
                    os.fsync(stream.fileno())
                data[name] = data.get(name,b"")+block
        if fs=="NTFS":
            os.link(drive/next(iter(data)),drive/"alias.bin")
            with (drive/"holes.bin").open("x+b",buffering=0) as f:
                sparse(f,1<<20)
                head,tail = rng.randbytes(65536),rng.randbytes(65536)
                f.write(head)
                f.seek((1<<20)-65536)
                f.write(tail)
            data["holes.bin"] = head+bytes((1<<20)-131072)+tail
            data["tiny.bin"] = rng.randbytes(48)
            (drive/"tiny.bin").write_bytes(data["tiny.bin"])
        (drive/"empty.bin").write_bytes(b"")
    return data


def oracle(raw,data):
    # Independently locate each sector by a unique prefix and compare its complete contents.
    keys = {}
    for name,content in data.items():
        if name=="tiny.bin":
            continue
        for i in range(0,len(content),B):
            part = content[i:i+B]
            if name=="holes.bin" and not any(part):
                continue
            expect(len(part)>=32 and part[:32] not in keys,"nonunique sector")
            keys[part[:32]] = name,i,part
    positions = defaultdict(dict)
    for p in range(0,SIZE,B):
        hit = keys.get(raw[p:p+32])
        if hit:
            name,i,part = hit
            expect(i not in positions[name] and raw[p:p+len(part)]==part,"ambiguous oracle")
            positions[name][i] = (p,len(part))
    expect(sum(map(len,positions.values()))==len(keys),"missing oracle bytes")
    if "tiny.bin" in data:
        positions["alias.bin"] = positions[next(iter(data))].copy()
    fragmented = 0
    for name,runs in positions.items():
        seq = [runs[i][0] for i in sorted(runs)]
        if name.startswith("large") and any(q!=p+B for p,q in zip(seq,seq[1:])):
            fragmented += 1
    return positions,fragmented


def fixture(folder,vhd,raw,names,locations):
    damaged = bytearray(raw)
    # 24 failed, 24 unknown, 24 deferred, 48 retried using the test VHD.
    targets = [locations[n][4096][0] for n in names[:120]]
    faults = set(targets[72::4])
    transient = set(targets[74::4])
    old = {p:("-" if i<24 else "*" if 48<=i<72 else "?") for i,p in enumerate(targets)}
    old[8*B] = "-"   # before the partition
    rows, cursor = [],0
    for p,code in sorted(old.items()):
        if p>cursor:
            rows.append([cursor,p,"+"])
        rows.append([p,p+B,code])
        damaged[p:p+B] = bytes(B)
        cursor = p+B
    rows.append([cursor,SIZE,"+"])
    base = folder/"copy.img"
    base.write_bytes(damaged)
    table = put(folder/"state.json",dict(disk_size=SIZE,intervals=rows,stats=dict(
        rescued_bytes=SIZE-len(old)*B,untested_bytes=72*B,skipped_bytes=24*B,bad_bytes=25*B)))
    job = folder/"patch"
    with mounted(vhd):
        disk = WindowsDisk(job,vhd=vhd)
        native = disk.read
        def io(p,n):
            expect(p in targets[72:] and n==B,"unexpected read")
            if p in transient:
                transient.remove(p)
                raise win_error(1117)
            if p in faults:
                raise win_error(23)
            return native(p,n)
        disk.read = io
        wanted = range_groups([[[p,B]] for p in targets[72:]],SIZE,B)
        first = execute(disk,disk.token,True,wanted=wanted,adaptive=True)
        expect(first["errors"]==24,"missing injected failures")
        second = execute(disk,disk.token,True,wanted=wanted,adaptive=True,resume=True,refine=True)
        expect(second["selected_pending"]==12*B,"failed isolation")
    states = {p:{"-":"bad","?":"unknown","*":"deferred"}[s] for p,s in old.items()}
    for p in targets[72:]:
        states[p] = "bad" if p in faults else "patch"
    return dict(image=str(base),table=str(table),patch=str(job)),states


def measure(fs,project,locations,states,data,raw):
    index = project.map
    truth = defaultdict(dict)
    for name,expected in locations.items():
        for p,n in expected.values():
            truth[p][name] = n
    start = clock()
    matched = 0
    for name,expected in locations.items():
        observed = {}
        for e in index.by_name.get(name,()):
            expect(e.kind=="data","unexpected format")
            for pos in range(e.start,e.end,B):
                off = e.logical+pos-e.start
                expect(off not in observed,"overlapping output")
                observed[off] = (pos,min(B,e.end-pos))
        matched += observed==expected
    expect(matched==len(locations),"file to sector mismatch")
    forward = clock()-start
    expect(not index.by_name["empty.bin"],"empty file allocated")
    if fs=="NTFS":
        pieces = index.by_name["tiny.bin"]
        expect(pieces and all(e.kind=="resident" for e in pieces) and
               b"".join(raw[e.start:e.end] for e in pieces)==data["tiny.bin"],"resident")
    # Compare every LBA, including partition padding, slack and non-corpus metadata.
    start = clock()
    tp = fp = fn = incorrect = 0
    actual_bad,expected_bad = set(),set()
    corpus = set(locations)
    for p in range(0,SIZE,B):
        expected = truth.get(p,{})
        found = {name:n for name,(n,_,_) in index.links(p,p+B).items() if name in corpus}
        tp += len(found.keys() & expected.keys())
        fp += len(found.keys()-expected.keys())
        fn += len(expected.keys()-found.keys())
        incorrect += found!=expected
        if states.get(p)=="bad":
            expected_bad.update(expected)
            actual_bad.update(set(index.links(p,p+B,"bad")) & corpus)
    reverse = clock()-start
    expect(not (fp or fn or incorrect) and actual_bad==expected_bad,"reverse mismatch")
    for p,s in states.items():
        expect(index.stats(p,p+B)[s]==B,"state mismatch")
    expect(not index.links(8*B,9*B),"unassigned sector")
    totals = index.stats(0,SIZE)
    expect(sum(totals.values())==SIZE and all(totals[k]==B*v for k,v in Counter(states.values()).items()),
           "state totals")
    print(fs,"file matches",matched,"of",len(locations),"reverse sectors",SIZE//B,
          "TP FP FN",tp,fp,fn,"affected paths",len(expected_bad),
          "forward validation ms",round(forward*1000,2),"reverse validation ms",round(reverse*1000,2))
    return truth


def exercise(app, project, truth, names, states):
    root = app.root
    app.restore = names[:120]
    app.show(project)
    root.update()
    start = clock()
    preview = project.preview(app.selected)
    preview_time = clock()-start
    app.reviewed(preview)
    expect(plan_spans(preview).prefix[-1]==48*B,"incorrect minimum planned range")
    app.mask.set(True)
    app.redact()
    root.update()
    iid = next(i for i,n in app.display.items() if n==names[0])
    app.table.selection_set(iid)
    app.map_button.invoke()
    root.update()
    window = app.map_window
    expect(window.focused==names[0] and any(t[1] for t in window.tiles),"file highlight")
    window.reset()
    root.update()
    expect(any(t[2] for t in window.tiles),"plan overlay")
    # Inspect the full grid, then navigate down to an exact failed LBA.
    for (l,r),(state,hit,proposed) in zip(zip(window.edges,window.edges[1:]),window.tiles):
        expected = {s for p,s in states.items() if l*B<=p<r*B}
        key = next((k for k in ("bad","deferred","unknown","patch") if k in expected),"base")
        expect(key==state,"aggregate hides defect")
    p = next(p for p in states if names[0] in truth.get(p,{}))
    window.lba.set(str(p//B))
    window.jump()
    root.update()
    idx = window.edges.index(p//B)
    expect(window.tiles[idx][:2]==("bad",True),"precise tile")
    window.grid.event_generate("<Button-1>",x=int((idx%COLS+.5)*window.dx),
                               y=int((idx//COLS+.5)*window.dy))
    root.update()
    expect(window.selected==(p//B,p//B+1),"grid coordinate")
    window.mode.set("실패 포함")
    expect(set(window.links)==set(truth[p]),"reverse display")
    expect(all("item" not in str(window.listing.item(i)) for i in window.names),"private label")
    row = next(i for i,n in window.names.items() if n==names[0])
    window.listing.selection_set(row)
    root.update()
    window.reveal()
    root.update()
    expect(app.display[app.table.selection()[0]]==names[0] and len(app.selected)==120,"return selection")
    print("Tk round trip and masking passed, 48 planned sectors, preview ms",round(preview_time*1000,2))


def run(folder,fs):
    vhd = folder/"trial.vhd"
    data = populate(vhd,fs)
    start = clock()
    raw = vhd.read_bytes()
    load_time = clock()-start
    original = sha(raw)
    raw = raw[:SIZE]
    locations,fragments = oracle(raw,data)
    inputs,states = fixture(folder,vhd,raw,list(data),locations)
    print(fs,"fragmented large files",fragments,"of 8, VHD file read ms",round(load_time*1000,2))
    fingerprints = {p:sha(p.read_bytes()) for p in folder.rglob("*") if p.is_file()}
    with ExitStack() as stack:
        blocked = stack.enter_context(patch.object(WindowsDisk,"__init__",side_effect=AssertionError))
        start = clock()
        project = Project(inputs,paired=True)
        print(fs,"catalog incl index ms",round(1000*(clock()-start),2),
              "index only ms",round(1000*project.map.build_seconds,2))
        truth = measure(fs,project,locations,states,data,raw)
        root = tk.Tk()
        stack.callback(root.destroy)
        failures = []
        root.report_callback_exception = lambda *args:failures.append(args[0].__name__)
        exercise(Explorer(root),project,truth,list(data),states)
        expect(not failures,"GUI callback error")
        blocked.assert_not_called()
    expect(fingerprints[vhd]==original and all(sha(p.read_bytes())==h for p,h in fingerprints.items()),
           "inputs changed")


def bulk(folder):
    """FAT16 layout made directly in a local file, with an explicit volume offset."""
    unit=4096
    total=22000
    start=256
    fat_len=12
    heap=1+fat_len*2+4
    base=folder/'bulk.img'
    table=folder/'bulk.map'
    boot=bytearray(unit)
    boot[:11]=b'\xeb\x3c\x90LABFAT16'
    struct.pack_into('<HBHBHHBHHHII',boot,11,unit,1,1,2,512,total,248,fat_len,32,64,start,0)
    struct.pack_into('<BBBI11s8s',boot,36,128,0,41,42,b'NO NAME    ',b'FAT16   ')
    boot[510:512]=b'\x55\xaa'
    fat=bytearray(fat_len*unit)
    struct.pack_into('<HH',fat,0,0xfff8,0xffff)
    rootdir=bytearray(unit*4)
    gaps=[]
    with base.open('xb') as img:
        img.truncate((start+total)*unit)
        for d in range(40):
            first=2+d*4
            struct.pack_into('<11sB10xHHHI',rootdir,d*32,f'FOLD{d:04d}   '.encode(),16,0,33,first,0)
            for j in range(4):
                struct.pack_into('<H',fat,(first+j)*2,first+j+1 if j<3 else 65535)
            sub=bytearray(unit*4)
            for i in range(500):
                idx=d*500+i
                cluster=162+idx
                struct.pack_into('<H',fat,cluster*2,65535)
                struct.pack_into('<11sB10xHHHI',sub,i*32,f'ITEM{i:04d}BIN'.encode(),32,0,33,cluster,2500)
                if idx%100==0:gaps.append((start+heap+cluster-2)*unit)
            img.seek((start+heap+first-2)*unit)
            img.write(sub)
        img.seek(start*unit)
        img.write(boot+fat+fat+rootdir)
    p=0
    with table.open('w') as t:
        t.write('0 ? 1\n')
        for j,g in enumerate(gaps):
            state='-' if j%10==0 else '?'
            t.write(f'{p} {g-p} +\n{g} 4096 {state}\n')
            p=g+4096
        t.write(f'{p} {(start+total)*unit-p} +\n')
    started = clock()
    project = Project(dict(image=str(base),table=str(table)),unit,start*unit)
    index = project.map
    print("4KiB: 20000 files, catalog incl index ms",round((clock()-started)*1000,2),
          "index only ms",round(index.build_seconds*1000,2))
    expect(len(project.rows)==20000,"catalog size")
    for i in range(20000):
        p = (start+heap+160+i)*unit
        name = f"FOLD{i//500:04d}/ITEM{i%500:04d}.BIN"
        extent, = index.by_name[name]
        expect((extent.start,extent.end)==(p,p+2500),"4KiB extent")
        expect(set(index.links(p,p+unit))=={name} and not index.links(p+2500,p+unit),"4KiB slack")
    root = tk.Tk()
    try:
        app = Explorer(root)
        app.show(project)
        root.update()
        app.map_button.invoke()
        w = app.map_window
        root.update()
        started = clock()
        w.select(0,w.stop)
        root.update()
        print("4KiB: 20000 links, first page incl Tk ms",round((clock()-started)*1000,2))
        expect(len(w.links)==20000 and len(w.names)==250,"page size")
        w.page("links",1)
        expect(len(w.names)==250 and w.first_name==250,"page turn")
        w.mode.set("실패 포함")
        expect(len(w.links)==20,"4KiB bad only")
        w.mode.set("미확보 포함")
        expect(len(w.links)==200,"4KiB missing only")
    finally:
        root.destroy()


if __name__=="__main__":
    expect(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")
           =="github-hosted" and os.environ.get("RUNNER_OS")=="Windows","hosted Windows only")
    for fs in ("NTFS","FAT32","exFAT"):
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp).resolve(),fs)
        expect(not Path(tmp).exists(),"cleanup")
        print(fs,"source unchanged, detached and cleaned")
    with tempfile.TemporaryDirectory() as tmp:
        bulk(Path(tmp).resolve())
    expect(not Path(tmp).exists(),"bulk cleanup")
    print("4KiB: 20000 exact round trips, tail slack excluded, cleaned")
