"""Only in-memory inputs and temporary regular files."""
from test_windows import Fake, Stop, MIB
from unittest.mock import patch
from pathlib import Path
from threading import Event
import tempfile
import unittest
import physical as ui


class Imaging(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Fake(Path(tmp.name).resolve())
        mock = patch.object(ui,"WindowsDisk",return_value=self.d)
        self.factory = mock.start()
        self.addCleanup(mock.stop)

    def review(self,i=0):
        return ui.inspect("3",str(self.d.job),ui.MODES[i],"60",True)

    def test_no_probe(self):
        for n,stable in [("3",False),("",True),("-1",True),("X",True)]:
            with self.assertRaises(Stop):
                ui.inspect(n,str(self.d.job),ui.MODES[0],"60",stable)
        self.factory.assert_not_called()

    def test_denied(self):
        r = self.review()
        for code,ok in [("",True),(r.challenge,False)]:
            with self.assertRaisesRegex(Stop,"review_required"):
                ui.run(r,code,ok,Event(),ui.Meter())
        self.assertFalse(self.d.job.exists())

    def test_pause_resume(self):
        event = Event()
        read = self.d.read

        def pause(p,n):
            event.set()
            return read(p,n)
        r = self.review()
        with patch.object(self.d,"read",pause):
            result = ui.run(r,r.challenge,True,event,ui.Meter())
        self.assertEqual(result["status"],"paused")
        self.d.key = "other"
        with self.assertRaisesRegex(Stop,"wrong_image"):
            self.review(1)
        self.d.key = "first"
        r = self.review(1)
        meter = ui.Meter()
        result = ui.run(r,r.challenge,True,Event(),meter)
        self.assertEqual(result["status"],"finished")
        self.assertEqual(meter.latest["saved"],2*MIB)
        self.assertEqual(self.d.requests,[(i*MIB,MIB) for i in range(3)])
        r = self.review(1)
        with (self.d.job/"recovered.img").open("r+b") as f:
            f.write(b"x")
        with self.assertRaisesRegex(Stop,"output_changed"):
            ui.run(r,r.challenge,True,Event(),ui.Meter())
