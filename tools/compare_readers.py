"""Regular files only. Compare copy loops, never claim hardware throughput."""
import hashlib
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import tempfile
from time import perf_counter

SIZE = 32*1024**2


def python_copy(root,mode):
    step = 4096 if mode=="scatter" else 1024**2
    blocks = SIZE//step
    with (root/"fixture.img").open("rb",buffering=0) as src,(root/"python.img").open("xb",buffering=0) as dst:
        buf = bytearray(step)
        start = perf_counter()
        for i in range(blocks):
            pos = (i*2053%blocks if mode=="scatter" else i)*step
            src.seek(pos)
            if src.readinto(buf)!=step:
                raise IOError()
            dst.seek(pos)
            if dst.write(buf)!=step:
                raise IOError()
        os.fsync(dst.fileno())
        return (perf_counter()-start)*1000


def bench(root):
    src = root/"fixture.img"
    src.write_bytes(random.Random(51).randbytes(SIZE))
    truth = hashlib.sha256(src.read_bytes()).digest()
    subprocess.run(["rustc","-O",str(Path(__file__).with_name("benchmark.rs").resolve()),
                    "-o","bench"],cwd=root,check=True)
    for mode in ("sequential","scatter"):
        samples = {"python":[],"rust":[]}
        if mode=="sequential":
            samples["gnu"] = []
        for i in range(6):
            engines = list(samples)
            for engine in engines[i%len(engines):]+engines[:i%len(engines)]:
                output = root/(engine+".img")
                if engine=="python":
                    elapsed = python_copy(root,mode)
                elif engine=="rust":
                    elapsed = float(subprocess.check_output(["./bench",mode],cwd=root))
                else:
                    start = perf_counter()
                    subprocess.run(["ddrescue","-q","-c2048","fixture.img","gnu.img","gnu.map"],
                                   cwd=root,check=True)
                    with output.open("r+b") as f:
                        os.fsync(f.fileno())
                    elapsed = (perf_counter()-start)*1000
                    (root/"gnu.map").unlink()
                if hashlib.sha256(output.read_bytes()).digest()!=truth:
                    raise AssertionError("copy differs")
                samples[engine].append(elapsed)
                output.unlink()
        print("BENCH",mode,"32 MiB, 6 verified copies each, median ms",
              {k:round(median(v),3) for k,v in samples.items()})


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        bench(Path(tmp).resolve())
