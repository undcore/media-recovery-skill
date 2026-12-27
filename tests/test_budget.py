"""Oracle checks use explicit sets of sectors, independent of interval arithmetic."""
from pathlib import Path
from random import Random
import tempfile
import unittest
from test_guided import fixture
from budget import advise,solve
from project import Preview,Project
from rescue import encode,digest
from device import Stop


class Budget(unittest.TestCase):
    def test_oracle(self):
        rng = Random(500)
        for trial in range(180):
            items, sectors = [],{}
            for i in range(rng.randint(1,9)):
                start = i*8 if trial%2 else rng.randrange(10)
                blocks = set(range(start,start+rng.randint(1,6)))
                sectors[i] = blocks
                items.append((i,rng.randint(1,10),len(blocks),[(min(blocks),max(blocks)+1)]))
            limit = rng.randrange(18)
            def score(names):
                cost = len(set().union(*(sectors[i] for i in names)))
                return (sum(items[i][1] for i in names),-cost) if cost<=limit else (-1,0)
            best = max(score([i for i in sectors if mask>>i&1]) for mask in range(1<<len(items)))
            names,cost,exact = solve(items,limit)
            self.assertTrue(exact)
            self.assertEqual(score(names),best)
            self.assertEqual(cost,-best[1])

    def test_large_conservative(self):
        items = [(i,i%50+1,512,[(i*512,i*512+512)]) for i in range(4100)]
        names,cost,exact = solve(items,51300)
        self.assertFalse(exact)
        self.assertEqual(len(set(names))*512,cost)
        self.assertEqual(cost,51200)

    def test_mixed(self):
        body = dict(unit=512,size=8192,sweep=[[[0,512]],[[2048,512]]],refine=[[[512,512]]])
        rows = [dict(name="a",status="pending",bytes=dict(sweep=512,refine=512)),
                dict(name="b",status="pending",bytes=dict(sweep=512,hold=512)),
                dict(name="c",status="saved_matches_image"),
                dict(name="d",status="saved_verified"),dict(name="e",status="map_covered")]
        p = Preview(tuple("abcde"),dict(files=rows,summary=dict(warnings=["metadata_skipped"])),
                    {},dict(plan=body,checksum=digest(encode(body))))
        self.assertEqual(advise(p,1023)["reason"],"no_fit")
        result = advise(p,2048,{"b":100})
        self.assertEqual(result["names"],("a",))
        self.assertEqual(result["cost"],1024)
        self.assertEqual([result[k] for k in ("ready","saved","review","held")],[1]*4)
        self.assertIn("metadata_skipped",result["warnings"])
        body["sweep"].clear()
        with self.assertRaises(Stop):
            advise(p,4096)

    def test_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            values,source,data = fixture(Path(directory).resolve())
            p = Project(values).preview(data)
            source.unlink()
            for amount,weights in ((-1,{}),(True,{}),(10,{"ghost":1}),(100,{"NOTES.TXT":101})):
                with self.assertRaises(Stop):
                    advise(p,amount,weights)
            self.assertEqual(advise(p,0)["reason"],"no_fit")
            self.assertEqual(advise(p,512)["names"],("NOTES.TXT",))
            self.assertEqual(advise(p,2048,{"SPLIT.BIN":10})["names"],("SPLIT.BIN",))
