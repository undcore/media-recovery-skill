"""Offline selection and bounded regular-file readers. No device discovery."""
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from device import MIB, guard
from rescue import digest, encode, identity
from triage import check, number

PHOTO = set("jpg jpeg png gif bmp tif tiff heic heif webp dng cr2 cr3 nef arw rw2 raf orf avif".split())
DOC = set("hwp hwpx pdf doc docx xls xlsx ppt pptx txt csv odt ods odp rtf md".split())
PROFILES = {"사진과 문서":PHOTO|DOC,"사진":PHOTO,"문서":DOC,
            "영상":set("mp4 mov mkv avi mts m2ts m4v wmv webm 3gp".split())}


def matches(names, profile):
    return {n for n in names if Path(n).suffix[1:].casefold() in PROFILES[profile]}


def prioritize(wanted,preview,refine,profile):
    """Use the same file order as history.analyze. Leave reviewed byte bounds intact."""
    if not profile:
        return
    phase = "refine" if refine else "sweep"
    names = [r["name"] for r in preview.report["files"] if r.get("bytes",{}).get(phase)]
    guard(len(names)==len(wanted.groups),"stale_review")
    first = matches(names,profile)
    wanted.groups = [((0 if name in first else 1,cost),spans)
                     for name,(cost,spans) in zip(names,wanted.groups)]


class ImageReader:
    """An explicitly paired, complete flat donor on stable storage."""
    def __init__(self,job,source,project,gnu):
        self.job,self.source,self.gnu = job,source,gnu
        self.unit = project.unit
        info = check(source)
        self.size = info.st_size
        guard(self.size==project.map.size,"wrong_geometry")
        guard(not source.samefile(project.paths["image"]),"same_image")
        if "patch" in project.paths:
            guard(not source.samefile(job/"recovered.img"),"same_image")
        self.parent = check(job.parent,directory=True)
        with source.open("rb") as f:
            self.signature = identity(f,source=True)
        self.key = digest(encode(["flat-donor",self.signature,self.unit]))
        self.token = digest(encode([self.key,str(job)]))
        if gnu:
            guard(sys.platform.startswith("linux") and Path("/usr/bin/ddrescue").is_file(),
                  "gnu_required")

    def verify(self):
        guard(identity(self.stream,source=True)==self.signature and
              os.path.samestat(os.fstat(self.stream.fileno()),check(self.source)),"device_changed")

    @contextmanager
    def connect(self):
        guard(os.path.samestat(self.parent,check(self.job.parent,directory=True)),"destination_changed")
        with self.source.open("rb",buffering=0) as self.stream:
            self.verify()
            yield self
            self.verify()

    def read(self,p,n):
        guard(0<=p and 0<n<=MIB and p+n<=self.size and p%self.unit==n%self.unit==0,"alignment")
        self.verify()
        try:
            if self.gnu:
                return self.gnu_read(p,n)
            self.stream.seek(p)
            data = self.stream.read(n)
            guard(len(data)==n,"short_read")
            return data
        finally:
            self.verify()

    def gnu_read(self,p,n):
        # Inherit an already checked, read-only descriptor. Never shell out with user paths.
        fd = self.stream.fileno()
        with tempfile.TemporaryDirectory(dir=self.job) as tmp:
            args = ["/usr/bin/ddrescue","-q","-c1","-b",str(self.unit),
                    "-i",str(p),"-o","0","-s",str(n),f"/proc/self/fd/{fd}","block","state"]
            run = subprocess.run(args,cwd=tmp,pass_fds=(fd,),stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=120)
            guard(run.returncode==0,"gnu_failed")
            # A zero exit code alone is insufficient. Unread bytes must never be promoted.
            cursor = p
            for line in (Path(tmp)/"state").read_text("ascii").splitlines():
                row = line.partition("#")[0].split()
                if len(row)==3 and row[2]=="+":
                    a,length = map(number,row[:2])
                    guard(cursor<=a and 0<length<=p+n-a,"gnu_coverage")
                    if a!=cursor:
                        raise OSError(errno.EIO,"incomplete GNU block")
                    cursor += length
            if cursor!=p+n:
                raise OSError(errno.EIO,"incomplete GNU block")
            data = (Path(tmp)/"block").read_bytes()
            guard(len(data)==n,"short_read")
            return data
