"""Exercise review reads and explicit, revision-bound acknowledgements."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec=importlib.util.spec_from_file_location("integrity",Path(__file__).resolve().parents[1]/"plugins/mediaIntegrity/mediaIntegrity.py")
plugin=importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)

class ReviewResults(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config=Path(self.temp.name)
        self.directory=self.config/"media-integrity"

    def review(self,**args):
        return plugin.main({"server_connection":{"Dir":str(self.config)},"args":{"action":"review",**args}})

    def test_no_scan_no_writes(self):
        result=self.review()
        self.assertIsNone(result["scan"])
        self.assertFalse(self.directory.exists())

    def test_read_concurrent_writer_and_paginate_latest_only(self):
        store=plugin.Store(str(self.directory))
        self.addCleanup(store.close)
        db=store.db
        db.execute("INSERT INTO runs VALUES(?,?,?,?,0,0,1,0,60,0)",
                   ("full","current",json.dumps(["/data"]),"2026-12-30T20:20:00+00:00"))
        db.execute("INSERT INTO runs VALUES(?,?,?,?,1,0,1,0,1,0)",
                   ("quick","quickrun",json.dumps(["/data"]),"2026-12-30T19:00:00+00:00"))
        for i in range(60):
            raw=f"/data/test-{i:02}.mp4".encode()
            db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?)",
                       ("full",raw,"",100,"video","DECODE_REVIEW","test error","2026-12-30T20:20:01+00:00","current"))
        db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?)",
                   ("full",b"/data/stale.mp4","",100,"video","MISSING","","2026-12-29T00:00:00+00:00","old"))
        db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?)",
                   ("quick",b"/data/test-00.mp4","",100,"video","READ_OK_UNVERIFIED","","2026-12-30T19:00:01+00:00","quickrun"))
        db.execute("INSERT INTO links VALUES(?,?,?,?,?)",("full","current",b"/data/test-00.mp4","scene","123"))
        db.commit()
        first=self.review()
        self.assertFalse(first["scan"]["complete"])
        self.assertEqual(first["scan"]["flagged"],60)
        self.assertEqual(first["scan"]["size_bytes"],6000)
        self.assertEqual(first["matching"],60)
        self.assertEqual(len(first["rows"]),50)
        self.assertEqual(first["rows"][0]["links"],[{"kind":"scene","id":"123"}])
        self.assertEqual(self.review(page=2)["rows"][0]["path"],"/data/test-50.mp4")
        self.assertEqual(len(self.review(page=99)["rows"]),10)
        self.assertEqual(self.review(filter="unindexed")["matching"],59)
        self.assertEqual(self.review(search="TEST-00")["matching"],1)
        self.assertEqual(self.review(search="stale")["matching"],0)
        self.assertEqual(self.review(mode="quick")["matching"],0)
        self.assertEqual(self.review(mode="quick",filter="all")["matching"],1)
        db.execute("UPDATE runs SET index_complete=0 WHERE mode='full'")
        db.commit()
        unindexed=self.review(filter="unindexed")
        self.assertIsNone(unindexed["scan"]["unindexed_media"])
        self.assertEqual(unindexed["matching"],0)
        self.assertEqual(self.review()["rows"][1]["indexed"],"unknown")
        # An operation remains read-only, even with the actual scan lock held.
        self.assertEqual(db.execute("SELECT COUNT(*) FROM records").fetchone()[0],62)

    def test_acknowledgement_and_dvd_groups(self):
        store=plugin.Store(str(self.directory))
        self.addCleanup(store.close)
        db=store.db
        db.execute("INSERT INTO runs VALUES(?,?,?,?,1,0,1,0,4,0)",
                   ("full","run",json.dumps(["/data"]),"2026-12-30T20:20:00+00:00"))
        timing="[null @ 0x123] Application provided invalid, non monotonically increasing dts to muxer in stream 0: 20 >= 19"
        cases=[
            (b"/data/disc1/VIDEO_TS/VTS_01_0.VOB",100,timing),
            (b"/data/disc1/VIDEO_TS/VTS_01_1.VOB",200,timing+" [ac3] incomplete frame"),
            (b"/data/disc2/video_ts/VTS_01_0.vob",300,timing+" Last message repeated 2 times"),
            (b"/data/standalone.vob",400,"[ac3] incomplete frame"),
        ]
        for raw,size,detail in cases:
            db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?)",
                       ("full",raw,"stamp",size,"video","DECODE_REVIEW",detail,"2026-12-30T20:20:01+00:00","run"))
        db.commit()
        result=self.review()
        self.assertEqual(result["scan"]["pending_review"],4)
        self.assertEqual(result["scan"]["dvd_flagged"],3)
        self.assertEqual([g["count"] for g in result["dvd_groups"]],[2,1])
        self.assertEqual([r["diagnostic"] for r in result["rows"]],["dvd_timestamp","dvd_decode","dvd_timestamp","decode"])
        self.assertEqual(self.review(filter="timestamp")["matching"],2)
        self.assertEqual(self.review(filter="dvd",group=result["dvd_groups"][0]["key"])["matching"],2)
        self.assertEqual(self.review(sort="size")["rows"][0]["path"],"/data/standalone.vob")
        self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='review_ack'").fetchone())
        row=result["rows"][0]
        def acknowledge(row,value):
            return plugin.main({"server_connection":{"Dir":str(self.config)},"args":{
                "action":"set_review","mode":"full","key":row["key"],"token":row["token"],"acknowledged":value}})
        self.assertEqual(acknowledge(row,True),{"acknowledged":True})
        self.assertEqual(self.review()["matching"],3)
        self.assertEqual(self.review()["scan"]["flagged"],4)
        self.assertEqual(self.review()["dvd_groups"][0]["pending"],1)
        self.assertEqual(self.review(filter="reviewed")["matching"],1)
        self.assertEqual(self.review(filter="flagged")["matching"],4)
        self.assertEqual(acknowledge(row,False),{"acknowledged":False})
        self.assertEqual(self.review()["matching"],4)
        acknowledge(row,True)
        db.execute("UPDATE runs SET run='next' WHERE mode='full'")
        db.execute("UPDATE records SET seen='next' WHERE mode='full'")
        db.commit()
        self.assertEqual(self.review(filter="reviewed")["matching"],1)
        db.execute("UPDATE records SET checked='2026-12-31T00:00:00+00:00' WHERE path=?",(cases[0][0],))
        db.commit()
        self.assertEqual(self.review()["matching"],4)
        self.assertEqual(self.review(filter="reviewed")["matching"],0)
        with self.assertRaises(ValueError):
            acknowledge(row,True)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM records WHERE status='DECODE_REVIEW'").fetchone()[0],4)

    def test_invalid_input(self):
        for kwargs in ({"mode":"bad"},{"filter":"bad"},{"page":0},{"page":True},{"search":"a"*257},{"sort":"bad"},{"group":"xyz"}):
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):
                self.review(**kwargs)

if __name__=="__main__":
    unittest.main()
