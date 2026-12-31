"""Archive-aware physical index query and coverage/resume semantics."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

spec=importlib.util.spec_from_file_location("integrity_archive",Path(__file__).resolve().parents[1]/"plugins/mediaIntegrity/mediaIntegrity.py")
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)

class ArchiveIndex(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        base=Path(self.tmp.name)
        self.root=base/"media";self.root.mkdir()
        self.store=p.Store(str(base/"state"));self.addCleanup(self.store.close)
        self.zip=self.root/"gallery.zip"
        with zipfile.ZipFile(self.zip,"w") as z:
            z.writestr("1.jpg",b"test bytes")
            z.writestr("2.jpg",b"test bytes")
        self.video=self.root/"video.mp4";self.video.write_bytes(b"test")
        self.missing=self.root/"missing.zip"
        self.unindexed=self.root/"unindexed.jpg";self.unindexed.write_bytes(b"test")
        class API(p.Stash):
            def __init__(self,outer): self.outer=outer;self.calls=[];self.bad=False
            def gql(self,query,variables):
                self.calls.append((query,variables))
                if "findFiles" in query:
                    assert variables["scope"]["zip_file"]=={"modifier":"IS_NULL"}
                    rows=[{"id":str(i),"path":str(path),"zip_file":None} for i,path in enumerate([self.outer.zip,self.outer.video,self.outer.missing],1)]
                    if self.bad:
                        rows.append({"id":"4","path":str(self.outer.zip/"1.jpg"),"zip_file":{"id":"1"}})
                    return {"findFiles":{"count":len(rows),"files":rows}}
                if "findScenes" in query:
                    return {"findScenes":{"count":1,"scenes":[{"id":"1","files":[{"path":str(self.outer.video),"zip_file":None}]}]}}
                if "findImages" in query:
                    return {"findImages":{"count":0,"images":[]}}
                raise AssertionError(query)
        self.api=API(self)
    def scan(self,action="quick",scope="archive"):
        return p.scan(self.store,[str(self.root)],self.api,action,None,None,2,0,parallel=False,index_mode=scope)
    def review(self):
        return p.review_results(self.store.directory,{"mode":"quick","filter":"all"})
    def test_archive_paths_and_switching(self):
        result=self.scan()
        self.assertEqual(result["files"],4)
        self.assertEqual(result["results"]["MISSING"],1)
        self.assertEqual(len(self.api.calls),1)
        self.assertIn("findFiles",self.api.calls[0][0])
        progress=p.scan_progress_results(self.store.directory)["scans"]["quick"]
        self.assertEqual(progress["index_progress"]["archive_paths"],2)
        self.assertEqual(progress["index_progress"]["unique_paths"],3)
        self.assertEqual(progress["index_progress"]["indexed_only_paths"],1)
        review=self.review()
        self.assertEqual(review["scan"]["index_mode"],"archive")
        self.assertEqual(review["scan"]["unindexed_media"],1)
        self.assertTrue(any(row["path"]==str(self.zip) and row["indexed"]=="yes" for row in review["rows"]))
        self.assertEqual(self.scan("resume_quick")["files"],4)
        self.assertEqual(len(self.api.calls),1)
        with self.assertRaisesRegex(ValueError,"different cross-check mode"):
            self.scan("resume_quick","full")
        self.assertEqual(self.scan("resume_quick","none")["files"],3)
        self.assertEqual(len(self.api.calls),1)
        self.assertIsNone(self.review()["scan"]["unindexed_media"])
        self.assertTrue(all(r["indexed"]=="unknown" for r in self.review()["rows"]))
        self.assertEqual(self.scan("resume_quick_index","scenes")["files"],3)
        self.assertEqual(len(self.api.calls),2)
        self.assertIsNone(self.review()["scan"]["unindexed_media"])
        self.assertEqual(self.scan("resume_quick_index","archive")["files"],4)
        self.assertEqual(len(self.api.calls),3)
    def test_file_type_progress_and_legacy_snapshot(self):
        (self.root/"track.mp3").write_bytes(b"audio")
        (self.root/"note.txt").write_bytes(b"other")
        result=self.scan()
        state=p.scan_progress_results(self.store.directory)["scans"]["quick"]
        types=state["file_types"]
        self.assertEqual({k:v["found"] for k,v in types.items()},{"video":1,"archive":2,"image":1,"audio":1,"other":1})
        self.assertEqual(sum(v["processed"] for v in types.values()),result["files"])
        self.assertEqual(sum(v["checked"] for v in types.values()),6)
        self.assertEqual(sum(v["reused"] for v in types.values()),0)
        self.scan("resume_quick")
        state=p.scan_progress_results(self.store.directory)["scans"]["quick"]
        types=state["file_types"]
        self.assertEqual(types["archive"],{"found":2,"processed":2,"checked":1,"reused":1})
        self.assertEqual(sum(v["reused"] for v in types.values()),5)
        saved=self.store.db.execute("SELECT state FROM scan_progress WHERE mode='quick' AND run=?",(state["run"],)).fetchone()
        old=json.loads(saved[0]);old.pop("file_types")
        self.store.db.execute("UPDATE scan_progress SET state=? WHERE mode='quick' AND run=?",(json.dumps(old),state["run"]))
        self.store.db.commit()
        legacy=p.file_type_breakdown(self.store.directory,{"mode":"quick","run":state["run"]})
        self.assertEqual({k:v["found"] for k,v in legacy["file_types"].items()},{k:v["found"] for k,v in types.items()})
        self.assertEqual({k:v["processed"] for k,v in legacy["file_types"].items()},{k:v["processed"] for k,v in types.items()})
        self.assertTrue(all(v["checked"] is None and v["reused"] is None for v in legacy["file_types"].values()))
        self.assertTrue(legacy["total_known"])
        with self.assertRaisesRegex(ValueError,"Scan changed"):
            p.file_type_breakdown(self.store.directory,{"mode":"quick","run":"obsolete"})

    def test_server_filter_failure_not_complete(self):
        self.api.bad=True
        result=self.scan()
        self.assertFalse(result["index_complete"])
        self.assertIsNone(self.review()["scan"]["unindexed_media"])

if __name__=="__main__":
    unittest.main()
