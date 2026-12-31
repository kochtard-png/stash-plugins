"""Page checkpoints, safe API retries and index-only maintenance."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
import urllib.error

spec=importlib.util.spec_from_file_location("integrity_index_resume",Path(__file__).resolve().parents[1]/"plugins/mediaIntegrity/mediaIntegrity.py")
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)

class API(p.Stash):
    def __init__(self,root):
        self.rows=[{"id":str(n+1),"path":str(root/f"image{n}.jpg"),"zip_file":None} for n in range(1201)]
        self.calls=[]
        self.fail_page=None
        self.transient=0
    def object_page(self,kind,roots,page,include_tags=True):
        self.calls.append(page)
        if page==self.fail_page:
            if self.transient:
                self.transient-=1
                raise p.StashConnectionError("Stash API HTTP 503",True)
            raise p.StashConnectionError("Stash API HTTP 403")
        return len(self.rows),self.rows[(page-1)*500:page*500]

class IndexResume(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)/"media";root.mkdir();self.root=root
        self.store=p.Store(str(Path(tmp.name)/"state"));self.addCleanup(self.store.close)
        self.db=self.store.db;self.api=API(root)
        file=root/"image0.jpg";file.write_bytes(b"original")
        roots=json.dumps([str(root)])
        self.db.execute("INSERT INTO runs VALUES(?,?,?,?,1,0,0,0,1,0)",("full","run",roots,p.now()))
        self.db.execute("INSERT INTO inventory_cache VALUES(?,?,?,NULL,0,0)",("full",roots,p.now()))
        self.db.execute("INSERT INTO inventory_parts VALUES(?,?,0)",("full",os.fsencode(file)))
        progress=p.ScanProgress(self.db,"full","run")
        progress.update(phase="done",index_mode="archive",total=1,checked=1,finished=p.time.time())
        self.store.put("full",os.fsencode(file),file.stat(),"DECODE_OK","original result","run")
    def meta(self):
        return json.loads(self.db.execute("SELECT state FROM index_progress WHERE mode='full' AND run='run'").fetchone()[0])
    def test_resume_keeps_records_and_checks_boundary(self):
        old=self.db.execute("SELECT * FROM records").fetchall()
        self.api.fail_page=2
        self.api.transient=2
        with patch.object(p.time,"sleep") as sleep:
            result=p.index_only(self.store,self.api,"full",restart=True)
        self.assertFalse(result["index_complete"])
        self.assertEqual(self.meta()["counts"]["file"],500)
        self.assertEqual(self.meta()["pages"]["file"],1)
        self.assertEqual(self.meta()["retries"],2)
        self.assertIn("403",self.meta()["error"])
        self.assertEqual([c.args[0] for c in sleep.call_args_list],[2,4])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM links").fetchone()[0],500)
        self.api.fail_page=None;self.api.calls.clear()
        with patch.object(p,"inspect",side_effect=AssertionError("no media reading")):
            result=p.index_only(self.store,self.api,"full")
        self.assertTrue(result["index_complete"])
        self.assertEqual(self.api.calls,[1,2,3])
        self.assertEqual(self.meta()["counts"]["file"],1201)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM links").fetchone()[0],1201)
        self.assertEqual(old,self.db.execute("SELECT * FROM records").fetchall())
        self.assertEqual(result["indexed_pending_media"],1200)
        progress=p.scan_progress_results(self.store.directory)["scans"]["full"]
        self.assertEqual(progress["file_types"]["image"],{"found":1201,"processed":1,"checked":None,"reused":None})
        self.assertEqual(progress["remaining"],1200)
        self.assertFalse(result["complete"])
        self.assertTrue(self.meta()["resumed"])
        self.assertEqual(self.db.execute("SELECT completed,index_complete FROM runs").fetchone(),(0,1))
    def test_boundary_drift_and_legacy_checkpoint(self):
        with self.assertRaisesRegex(ValueError,"no compatible page checkpoint"):
            p.index_only(self.store,self.api,"full")
        self.api.fail_page=2
        p.index_only(self.store,self.api,"full",restart=True)
        self.api.fail_page=None;self.api.rows[499]["path"]=str(self.root/"changed.jpg")
        result=p.index_only(self.store,self.api,"full")
        self.assertFalse(result["index_complete"])
        self.assertIn("changed since checkpoint",self.meta()["error"])
        self.assertEqual(self.meta()["counts"]["file"],500)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM links").fetchone()[0],500)
    def test_retry_exhaustion(self):
        self.api.fail_page=1;self.api.transient=10
        with patch.object(p.time,"sleep") as sleep:
            result=p.index_only(self.store,self.api,"full",restart=True)
        self.assertFalse(result["index_complete"])
        self.assertEqual(self.api.calls,[1]*6)
        self.assertEqual([c.args[0] for c in sleep.call_args_list],[2,4,8,16,32])
        self.assertEqual(self.meta()["retries"],5)
        self.assertEqual(self.meta()["error"],"Stash API HTTP 503")
    def test_http_error_status_is_sanitized(self):
        api=p.Stash({"Scheme":"http","Host":"127.0.0.1","Port":9999})
        for status,retryable in ((503,True),(401,False)):
            api.opener=Mock()
            api.opener.open.side_effect=urllib.error.HTTPError("http://localhost/graphql",status,"private response header",{},None)
            with self.assertRaises(p.StashConnectionError) as ctx:
                api.gql("query { x }")
            self.assertEqual(str(ctx.exception),f"Stash API HTTP {status}")
            self.assertEqual(ctx.exception.retryable,retryable)

if __name__=="__main__": unittest.main()
