"""One adaptive pass. Publish immutable UI snapshots, never file names or payloads."""
from collections import Counter
from time import perf_counter, thread_time

from device import guard


class Meter:
    def __init__(self):
        self.latest = self.result = None
        self.cost = Counter()
        self.read_cpu = 0.0

    def start(self, disk, spans):
        self.disk, self.spans = disk, spans
        self.native = getattr(disk,"readfile_seconds",0)
        self.total = spans.prefix[-1]
        guard(self.total>0,"no_matching_work")
        self.tiles = [0]*min(96,self.total//disk.unit)
        self.latency = [0]*len(self.tiles)
        self.good = self.failed = self.errors = self.requests = self.saved = 0
        self.cpu, self.begin = thread_time(), perf_counter()
        self.publish()

    def call(self, key, fn, *args):
        start = perf_counter()
        try:
            return fn(*args)
        finally:
            self.cost[key] += perf_counter()-start

    def publish(self, pos=None):
        now = perf_counter()
        self.latest = dict(total=self.total,good=self.good,failed=self.failed,
                           errors=self.errors,requests=self.requests,saved=self.saved,
                           elapsed=now-self.begin,waiting=now if pos is not None else None,
                           lba=None if pos is None else pos//self.disk.unit,
                           tiles=tuple(self.tiles),latency=tuple(self.latency),cost=dict(self.cost))

    def read(self, fn, pos, n):
        self.requests += 1
        self.publish(pos)
        started = perf_counter()
        cpu = thread_time()
        try:
            return self.call("read",fn,pos,n)
        finally:
            self.read_cpu += thread_time()-cpu
            delay = perf_counter()-started
            grade = 1+(delay>=.025)+(delay>=.1)+(delay>=1)
            a = self.spans.before(pos)
            count = len(self.latency)
            for i in range(a*count//self.total,(a+n-1)*count//self.total+1):
                self.latency[i] = max(self.latency[i],grade)
            self.publish()

    def mark(self, pos, n, status):
        # Compress selected address space only. A failed fragment wins in a mixed tile.
        a = self.spans.before(pos)
        b = a+n
        count = len(self.tiles)
        if status=="+":
            self.good += n
        else:
            self.failed += n
        for i in range(a*count//self.total,(b-1)*count//self.total+1):
            self.tiles[i] = max(self.tiles[i],{"+":1,"*":2,"-":3}[status])
        self.publish()

    def checkpoint(self):
        self.saved = self.good
        self.publish()

    def finish(self):
        self.publish()
        wall = self.latest["elapsed"]
        # Native calls are nested within read, and thread CPU overlaps wall components.
        self.result = dict(self.cost,wall=wall,other=wall-sum(self.cost.values()),
                           cpu=thread_time()-self.cpu,read_cpu=self.read_cpu,
                           native=getattr(self.disk,"readfile_seconds",0)-self.native)
        return self.result
