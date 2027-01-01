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

    def test_sort_and_combine_index_kind_id_and_date_filters(self):
        store=plugin.Store(str(self.directory))
        self.addCleanup(store.close)
        db=store.db
        db.execute("INSERT INTO runs VALUES(?,?,?,?,1,0,1,0,5,0)",
                   ("full","run",json.dumps(["/data"]),"2026-12-30T20:20:00+00:00"))
        records=[
            (b"/data/a.mp4","video","DECODE_OK","2026-12-31T01:00:00+00:00",200),
            (b"/data/b.jpg","image","DECODE_REVIEW","2026-12-30T01:00:00+00:00",50),
            (b"/data/c.mp4","video","MISSING","2027-01-01T01:00:00+00:00",0),
            (b"/data/d.mp4","video","DECODE_REVIEW","2027-01-01T02:00:00+00:00",100),
            (b"/data/e.zip","archive","ARCHIVE_CRC_OK","2026-12-29T01:00:00+00:00",300),
        ]
        for path,kind,status,checked,size in records:
            db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?)",("full",path,"stamp",size,kind,status,"",checked,"run"))
        for path,id_ in [(records[0][0],"42"),(records[2][0],"7"),(records[4][0],"11")]:
            db.execute("INSERT INTO links VALUES(?,?,?,?,?)",("full","run",path,"file",id_))
        db.commit()
        def paths(**kw): return [r["path"] for r in self.review(filter="all",**kw)["rows"]]
        self.assertEqual(paths(stash_status="found"),["/data/a.mp4","/data/e.zip"])
        self.assertEqual(paths(stash_status="missing"),["/data/c.mp4"])
        self.assertEqual(paths(stash_status="not_indexed"),["/data/b.jpg","/data/d.mp4"])
        self.assertEqual(paths(stash_status="unknown"),[])
        self.assertEqual(paths(stash_id="42",file_kind="video"),["/data/a.mp4"])
        self.assertEqual(paths(stash_id="42",file_kind="image"),[])
        self.assertEqual(paths(file_kind="video",checked_from="2027-01-01",checked_to="2027-01-01",sort="checked"),["/data/d.mp4","/data/c.mp4"])
        self.assertEqual(paths(sort="checked_asc")[0],"/data/e.zip")
        self.assertEqual(paths(sort="stash_id")[:3],["/data/c.mp4","/data/e.zip","/data/a.mp4"])
        self.assertEqual(paths(sort="size_asc")[0],"/data/c.mp4")
        self.assertRaises(ValueError,self.review,stash_id="42 OR 1=1")
        self.assertRaises(ValueError,self.review,checked_from="2027-01-02",checked_to="2027-01-01")
        db.execute("UPDATE runs SET index_complete=0 WHERE mode='full'")
        db.commit()
        self.assertEqual(paths(stash_status="not_indexed"),[])
        self.assertEqual(paths(stash_status="unknown"),["/data/b.jpg","/data/d.mp4"])
        self.assertEqual(paths(stash_status="found"),["/data/a.mp4","/data/e.zip"])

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

    def test_progress_read_only_and_lifecycle(self):
        from unittest.mock import patch
        def snapshot():
            return plugin.main({"server_connection":{"Dir":str(self.config)},"args":{"action":"progress"}})
        self.assertEqual(snapshot()["scans"],{})
        self.assertFalse(self.directory.exists())
        store=plugin.Store(str(self.directory))
        self.addCleanup(store.close)
        root=self.config/"media"
        root.mkdir()
        (root/"test.txt").write_bytes(b"hello")
        class API:
            def objects(self,kind,roots):
                live=snapshot()["scans"]["quick"]
                assert live["active"] and live["phase"]=="index"
                assert live["total"] is None
                return []
        def inspect(*args):
            live=snapshot()["scans"]["quick"]
            self.assertTrue(live["active"])
            self.assertEqual(live["phase"],"checking")
            self.assertEqual(live["total"],1)
            self.assertEqual(live["remaining"],1)
            self.assertEqual(live["current"],str(root/"test.txt"))
            self.assertEqual(live["current_size"],5)
            return "READ_OK_UNVERIFIED",""
        with patch.object(plugin,"inspect",side_effect=inspect):
            plugin.scan(store,[str(root)],API(),"quick",None,None,2,0)
        done=snapshot()["scans"]["quick"]
        self.assertFalse(done["active"])
        self.assertEqual(done["phase"],"done")
        self.assertEqual(done["remaining"],0)
        self.assertEqual(done["checked_bytes"],5)
        self.assertEqual(done["checked"],1)
        plugin.scan(store,[str(root)],API(),"quick",None,None,2,0)
        reused=snapshot()["scans"]["quick"]
        self.assertEqual(reused["reused"],1)
        self.assertEqual(reused["reused_bytes"],5)
        self.assertEqual(reused["checked_bytes"],0)
        # Simulate an abrupt kill by leaving a nonterminal checkpoint with no scan lock.
        store.db.execute("UPDATE scan_progress SET state=? WHERE mode='quick'",
                         (json.dumps({**reused,"phase":"checking","finished":None}),))
        store.db.commit()
        interrupted=snapshot()["scans"]["quick"]
        self.assertEqual(interrupted["phase"],"interrupted")
        self.assertFalse(interrupted["active"])
        # Legacy history is not presented as a live scan or given invented totals.
        store.db.execute("DELETE FROM scan_progress")
        store.db.commit()
        self.assertEqual(snapshot()["scans"]["quick"]["phase"],"legacy")
        self.assertIsNone(snapshot()["scans"]["quick"]["active"])

    def test_resume_phases_and_legacy_migration(self):
        from unittest.mock import patch
        store=plugin.Store(str(self.directory))
        self.addCleanup(store.close)
        root=self.config/"media"
        root.mkdir()
        original=root/"original.txt"
        original.write_bytes(b"abc")
        missing=root/"old-index.mp4"
        class API:
            calls=0
            paths=[missing]
            def objects(self,kind,roots):
                self.calls+=1
                return [{"id":"1","files":[{"path":str(path)} for path in self.paths]}] if kind=="scene" else []
        api=API()
        def run(action):
            return plugin.scan(store,[str(root)],api,action,None,None,2,0)
        self.assertEqual(run("quick")["files"],2)
        self.assertEqual(api.calls,2)
        original.write_bytes(b"changed")
        (root/"new.txt").write_bytes(b"new")
        with patch.object(plugin.os,"walk",side_effect=AssertionError("must not enumerate")):
            fast=run("resume_quick")
        self.assertEqual(fast["files"],2)
        self.assertEqual(api.calls,2)
        state=plugin.scan_progress_results(self.directory)["scans"]["quick"]
        self.assertTrue(state["inventory_reused"])
        self.assertTrue(state["index_reused"])
        self.assertEqual(state["checked"],2) # changed and missing
        self.assertEqual(state["checked_bytes"],7)
        self.assertEqual(self.review(mode="quick",filter="all")["scan"]["index_reused"],True)
        # Refresh index only: newly indexed path included; old indexed-only path removed.
        indexed=root/"new.txt"
        api.paths=[indexed]
        with patch.object(plugin.os,"walk",side_effect=AssertionError("must not enumerate")):
            refreshed=run("resume_quick_index")
        self.assertEqual(refreshed["files"],2)
        self.assertEqual(api.calls,4)
        self.assertEqual(refreshed["flagged"],0)
        state=plugin.scan_progress_results(self.directory)["scans"]["quick"]
        self.assertTrue(state["inventory_reused"])
        self.assertFalse(state["index_reused"])
        (root/"newer.txt").write_bytes(b"more")
        api.paths=[]
        # Refresh filesystem only, retaining the old link snapshot.
        refreshed=run("resume_quick_files")
        self.assertEqual(refreshed["files"],3)
        self.assertEqual(api.calls,4)
        links=self.review(mode="quick",filter="all",search="new.txt")["rows"][0]["links"]
        self.assertEqual(links,[{"kind":"scene","id":"1"}])
        oldrun=store.run_id("quick")
        other=root/"sub"
        other.mkdir()
        with self.assertRaisesRegex(ValueError,"exact roots"):
            plugin.scan(store,[str(other)],api,"resume_quick",None,None,2,0)
        self.assertEqual(store.run_id("quick"),oldrun)
        # Simulate v0.1.4: only the last completed merged inventory exists.
        run("quick")
        store.db.execute("DELETE FROM inventory_cache")
        store.db.execute("DELETE FROM inventory_parts")
        store.db.commit()
        with patch.object(plugin.os,"walk",side_effect=AssertionError("must not enumerate")):
            run("resume_quick")
        self.assertEqual(store.db.execute("SELECT legacy FROM inventory_cache WHERE mode='quick'").fetchone()[0],1)
        with self.assertRaisesRegex(ValueError,"older inventory"):
            run("resume_quick_index")
        # A normal run creates independent phase snapshots again.
        run("quick")
        self.assertEqual(store.db.execute("SELECT legacy FROM inventory_cache WHERE mode='quick'").fetchone()[0],0)
        store.db.execute("UPDATE inventory_cache SET index_at=NULL WHERE mode='quick'")
        store.db.commit()
        oldrun=store.run_id("quick")
        with self.assertRaisesRegex(ValueError,"index cross-check did not complete"):
            run("resume_quick")
        self.assertEqual(store.run_id("quick"),oldrun)
        run("resume_quick_index")
        # Another mode no longer overwrites a reusable quick snapshot.
        plugin.scan(store,[str(root)],api,"full",None,None,2,0)
        calls=api.calls
        with patch.object(plugin.os,"walk",side_effect=AssertionError("must not enumerate")):
            self.assertEqual(run("resume_quick")["files"],3)
        self.assertEqual(api.calls,calls)

    def test_invalid_input(self):
        for kwargs in ({"mode":"bad"},{"filter":"bad"},{"page":0},{"page":True},{"search":"a"*257},{"sort":"bad"},{"group":"xyz"}):
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):
                self.review(**kwargs)

if __name__=="__main__":
    unittest.main()
