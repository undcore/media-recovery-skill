"""Exact boundaries, ambiguous mappings and large sparse address spaces."""
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
import random
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tools"))
from recovery_lab import make_volume
from project import Project
from device import Stop
from sector_map import SectorMap, cells, difference, plan_spans
from volumes import Entry
from windows import Spans
from ntfs_streams import Packed


class Links(unittest.TestCase):
    def make(self,entries, unit=512, volume=None, size=1<<20, gap=4096):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        table = Path(folder.name)/"progress.map"
        table.write_text(f"0 ? 1\n0 {gap} +\n{gap} {unit} -\n"
                         f"{gap+unit} {unit} /\n{gap+unit*2} {size-gap-unit*2} +\n")
        base = Spans([(0,gap),(gap+unit*2,size)])
        image = SimpleNamespace(size=size,base=base,good=base)
        vol = volume or SimpleNamespace(offset=0,resident={})
        return SectorMap(image,table,None,vol,entries,Counter(e.name for e in entries),unit)

    def test_fragmented_backwards_and_eof_slack(self):
        m = self.make([Entry("f",1025,[(8192,512),(4096,513)])])
        self.assertEqual([(e.start,e.logical) for e in m.by_name["f"]],[(8192,0),(4096,512)])
        self.assertEqual(m.links(4096,5120),{"f":(513,513,512)})
        self.assertFalse(m.links(4609,5120))
        self.assertFalse(m.links(3584,4096))
        self.assertFalse(m.links(4608,5120,"bad"))
        self.assertEqual(m.stats(4608,5120)["deferred"],512)

    def test_overlapping_aliases_nested_and_duplicate_paths(self):
        m = self.make([Entry("outer",32768,[(0,32768)]),Entry("alias",32768,[(0,32768)]),
                       Entry("short",20,[(4096,20)]),Entry("d",512,[(4096,512)]),
                       Entry("d",512,[(1024,512)]),Entry("old",1,[(4096,1)],deleted=True)])
        self.assertEqual(set(m.links(4096,4608,"bad")),{"outer","alias","short"})
        self.assertEqual(set(m.links(8192,8193)),{"outer","alias"})
        self.assertEqual(m.unlocated["d"],"ambiguous")
        self.assertNotIn("old",m.by_name)

    def test_sparse_compressed(self):
        packed = Packed(((4096,512),(10240,512)))
        m = self.make([Entry("packed",131072,[(None,65536),(packed,65536)]),
                       Entry("hole",512,[(None,512)]),Entry("zero",0,[])])
        self.assertEqual(m.unlocated,{"hole":"sparse","zero":"empty"})
        self.assertEqual(m.links(0,m.size),{"packed":(1024,512,512)})
        self.assertTrue(all(e.logical==65536 and e.kind=="packed" for e in m.by_name["packed"]))
        self.assertFalse(m.links(5120,10240))

    def test_resident_usa_and_fragmented_record(self):
        vol = SimpleNamespace(offset=4096,resident={1:(508,8,48)},record_size=1024,
                              layout=[(16384,1536),(8192,512)])
        m = self.make([Entry("tiny",8,[],inline=b"12345678",record_number=1)],volume=vol)
        self.assertEqual([(e.start,e.logical,e.length) for e in m.by_name["tiny"]],
                         [(22012,0,2),(21554,2,2),(12288,4,4)])
        self.assertFalse(m.links(22014,22016))

    def test_sparse_8tib_4k(self):
        total = 8<<40
        m = self.make([Entry("end",300,[(total-4096,300)])],unit=4096,size=total)
        self.assertEqual(m.links(total-4096,total),{"end":(300,0,0)})
        self.assertEqual(m.stats(0,total)["bad"],4096)
        self.assertEqual(len(m.ordered),1)
        for bounds in ((-1,total),(0,total+1),(42,42)):
            with self.assertRaises(Stop):
                m.links(*bounds)

    def test_cells_no_rounding_loss(self):
        for n in [1,37,895,896,897,262144,2**45+1]:
            bounds = cells(700,700+n,896)
            widths = [b-a for a,b in zip(bounds,bounds[1:])]
            self.assertTrue(min(widths)>0 and max(widths)-min(widths)<=1)
            self.assertEqual(sum(widths),n)
            self.assertEqual((bounds[0],bounds[-1]),(700,700+n))

    def test_many_owners_and_ranges(self):
        rng = random.Random(41)
        entries = []
        for i in range(500):
            start,n = rng.randrange(100000),rng.randrange(1,4000)
            entries.append(Entry(str(i),n,[(start,n)]))
        m = self.make(entries)
        for _ in range(500):
            a = rng.randrange(110000)
            b = a+rng.randrange(1,8000)
            expected = {}
            for e in entries:
                p,n = e.runs[0]
                lo,hi = max(p,a),min(p+n,b)
                if lo<hi:
                    expected[e.name] = (hi-lo,max(0,min(hi,5120)-max(lo,4096)),
                                        max(0,min(hi,4608)-max(lo,4096)))
            self.assertEqual(m.links(a,b),expected)

    def test_patch_supersedes_bad_and_plan_union(self):
        pending = Spans([(0,4096),(8192,10240)])
        good = Spans([(512,1024),(2048,8192),(10000,10240)])
        self.assertEqual(difference(pending,good).edges,[0,512,1024,2048,8192,10000])
        p = SimpleNamespace(plan={"plan":{"sweep":[[[0,512]],[[0,1024]]],"refine":[[[512,1024]]]}})
        self.assertEqual(plan_spans(p).prefix[-1],1536)
        self.assertEqual(plan_spans(None).edges,[])

    def test_project_index_and_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)/"fixture.img"
            raw,_ = make_volume(base)
            p = 24000*512
            table = Path(tmp)/"old.map"
            table.write_text(f"0 ? 1\n0 {p} +\n{p} 512 ?\n{p+512} {len(raw)-p-512} +\n")
            project = Project(dict(image=str(base),table=str(table)))
            item = project.map.by_name["SPLIT.BIN"]
            self.assertEqual([(e.start,e.end-e.start) for e in item],[(16384*512,1024),(p,977)])
            self.assertEqual(project.map.links(p,p+512,"missing"),{"SPLIT.BIN":(512,512,0)})
            preview = project.preview({"SPLIT.BIN"})
            self.assertEqual(plan_spans(preview).edges,[p,p+512])
            project.save(Path(tmp)/"private",preview.names,preview)
            self.assertEqual(sorted(x.name for x in (Path(tmp)/"private").iterdir()),
                             ["domain-sweep.map","project.json","report.json","resume.json","share.json","wanted.json"])
