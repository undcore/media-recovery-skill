"""Deterministic challenge on regular files, independent of the filesystem reader."""
import hashlib
import json
from pathlib import Path
import random
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/".agents/skills/media-recovery/scripts"))
from fusion import combine


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(root):
    rng = random.Random(5101)
    folders = [root/str(i) for i in range(3)]
    for f in folders:
        f.mkdir()
    indexes = [[],[],[]]
    hashes,truth,expected = {},{},{}
    for i in range(300):
        name = f"set{i//5}/자료 {i%5}.bin"
        n = (3<<20)+73 if i<5 else rng.randrange(4096,49152)
        original = rng.randbytes(n)
        truth[name] = original
        category = i%5
        # Each source misses a different interior interval. Extra gaps can
        # leave a single provider or none. Keep the valid endpoints intact.
        a,b,c,d = sorted(rng.sample(range(1,n-1),4))
        gaps = [[(a,b)],[(b,c)],[(c,d)]]
        if category==0:
            expected[name] = "merged"
        elif category==1:
            gaps[1] = [(a,c)]
            gaps[2] = [(a,d)]
            expected[name] = "incomplete"
        elif category==2:
            expected[name] = "conflict"
        elif category==3:
            gaps[2] = [(b,d)]
            expected[name] = "hash_mismatch"
        else:
            expected[name] = "unverified"
        if category!=4:
            hashes[name] = sha(original)
        for j,folder in enumerate(folders):
            x,y = gaps[j][0]
            payload = bytearray(original[:x]+original[y:])
            if category==2 and j==1:
                payload[rng.randrange(a)] ^= 1
            if category==3 and j==0:
                payload[rng.randrange(b,c)-(b-a)] ^= 1
            output = f"{i:08d}.partial"
            (folder/output).write_bytes(payload)
            indexes[j].append(dict(name=name,size=n,status="incomplete",missing_bytes=y-x,
                                   logical_pieces=[[0,x],[y,n-y]],output=output,sha256=sha(payload)))
    for folder,rows in zip(folders,indexes):
        rng.shuffle(rows)
        (folder/"index.json").write_text(json.dumps(dict(files=rows)),encoding="utf8")
    hp = root/"hashes.json"
    hp.write_text(json.dumps(hashes),encoding="ascii")
    preview = combine(folders,hp)
    result = combine(folders,hp,root/"output",preview["token"])
    if {r["name"]:r["status"] for r in result["files"]}!=expected:
        raise AssertionError("unexpected classification")
    count = 0
    for row in result["files"]:
        if row["status"]=="merged":
            if (root/"output"/row["output"]).read_bytes()!=truth[row["name"]]:
                raise AssertionError("wrong bytes")
            count += 1
        elif "output" in row:
            raise AssertionError("unsafe output")
    if count!=60 or len(list((root/"output").glob("*.bin")))!=count:
        raise AssertionError("wrong number of published files")
    print("FUSION stress",result["summary"],"exact=60/60 blocked=240/240 false_exports=0")


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp).resolve())
    if Path(tmp).exists():
        raise AssertionError("cleanup")
