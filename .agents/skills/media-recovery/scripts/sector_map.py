"""Byte-accurate payload index for an already validated offline volume."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from time import perf_counter

from device import guard
from ntfs_streams import Packed
from records import map_info, patch_info
from volumes import subset
from windows import Spans


@dataclass(frozen=True, slots=True)
class Extent:
    start: int
    end: int                     # exclusive, image-absolute
    name: str
    logical: int
    length: int                  # decoded unit length for a compressed fragment
    kind: str = "data"


def inline_parts(volume, number):
    """Map resident payload bytes through fragmented MFT runs and USA fixups."""
    pos,n,usa = volume.resident[number]
    base = number*volume.record_size
    while n:
        sector = pos//512+1
        end = 512*sector
        if pos < end-2:
            offset, count = pos,min(n,end-2-pos)
        else:
            offset, count = usa+2*sector+pos-(end-2),min(n,end-pos)
        for p,k in subset(volume.layout,base+offset,count):
            yield volume.offset+p,k
        pos += count
        n -= count


def payload(volume, item):
    logical = 0
    runs = item.runs
    kind = "data"
    if item.inline is not None and item.record_number in volume.resident:
        runs = inline_parts(volume,item.record_number)
        kind = "resident"
    for pos,n in runs:
        if isinstance(pos,Packed):
            for a,k in pos.parts:
                yield Extent(a,a+k,item.name,logical,n,"packed")
        elif pos is not None:
            yield Extent(pos,pos+n,item.name,logical,n,kind)
        logical += n


def clipped(spans, a, b):
    """Intersect a half-open byte range with an ordered interval union."""
    i = (bisect_right(spans.edges,a)//2)*2
    while i<len(spans.edges) and spans.edges[i]<b:
        yield max(a,spans.edges[i]), min(b,spans.edges[i+1])
        i += 2


def difference(left, right):
    def pieces():
        for a,b in zip(left.edges[::2],left.edges[1::2]):
            for p,q in clipped(right,a,b):
                if p>a:
                    yield a,p
                a = q
            if a<b:
                yield a,b
    return Spans(pieces())


def plan_spans(preview):
    if not preview or not preview.plan:
        return Spans([])
    plan = preview.plan["plan"]
    return Spans((a,a+n) for key in ("sweep","refine")
                 for group in plan[key] for a,n in group)


def cells(first, end, capacity):
    """Integer LBA boundaries without rounding overlaps or empty trailing cells."""
    guard(0<=first<end and capacity>0,"map_bounds")
    count = min(end-first,capacity)
    return [first+(end-first)*i//count for i in range(count+1)]


class SectorMap:
    def __init__(self,image,table,patch,volume,entries,counts,unit):
        started = perf_counter()
        self.unit, self.size = unit,image.size
        self.sectors = self.size//unit
        self.offset = volume.offset
        self.good = image.good
        deferred = []
        _,bad = map_info(table,self.size,image.base,deferred)
        retry,failed = patch_info(patch)
        pending = Spans(deferred+list(zip(retry.edges[::2],retry.edges[1::2])))
        self.bad = difference(Spans(bad+failed),self.good)
        self.deferred = difference(difference(pending,self.good),self.bad)
        self.layers = dict(bad=self.bad,deferred=self.deferred,
                           patch=difference(self.good,image.base),base=image.base)
        self.by_name = {}
        self.unlocated = {}
        for item in entries:
            if item.deleted or item.metadata_only:
                continue
            if counts[item.name]!=1:
                self.unlocated[item.name] = "ambiguous"
                continue
            parts = tuple(payload(volume,item))
            if not parts:
                self.unlocated[item.name] = ("empty" if not item.size else
                    "resident" if item.inline is not None else "sparse")
            for e in parts:
                guard(0<=e.start<e.end<=self.size,"extent_bounds")
            self.by_name[item.name] = parts
        self.ordered = sorted((e for parts in self.by_name.values() for e in parts),
                              key=lambda e:e.start)
        self.starts, self.high = [], []
        high = 0
        for e in self.ordered:
            self.starts.append(e.start)
            high = max(high,e.end)
            self.high.append(high)
        self.build_seconds = perf_counter()-started

    def extent_bytes(self,name):
        return Spans((e.start,e.end) for e in self.by_name.get(name,()))

    def intersect(self,a,b):
        guard(0<=a<b<=self.size,"map_bounds")
        # Prefix maxima retain earlier long runs and every overlapping hard link.
        for i in range(bisect_right(self.high,a),bisect_left(self.starts,b)):
            e = self.ordered[i]
            if e.end>a:
                yield e

    def stats(self,a,b):
        guard(0<=a<b<=self.size,"map_bounds")
        result = {k:v.before(b)-v.before(a) for k,v in self.layers.items()}
        result["unknown"] = b-a-sum(result.values())
        return result

    def links(self,a,b,mode="all"):
        """Per-name (payload, missing, failed) byte counts inside this region only."""
        groups = {}
        for e in self.intersect(a,b):
            groups.setdefault(e.name,[]).append((max(a,e.start),min(b,e.end)))
        out = {}
        for name,runs in groups.items():
            spans = Spans(runs)
            size = spans.prefix[-1]
            good = bad = 0
            for p,q in zip(spans.edges[::2],spans.edges[1::2]):
                good += self.good.before(q)-self.good.before(p)
                bad += self.bad.before(q)-self.bad.before(p)
            if mode=="all" or (mode=="missing" and size>good) or (mode=="bad" and bad):
                out[name] = (size,size-good,bad)
        return out
