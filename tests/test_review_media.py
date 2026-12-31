"""Opening media is read-only, scoped to the saved finding and bounded."""
import base64
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
spec=importlib.util.spec_from_file_location("integrity_viewer",Path(__file__).resolve().parents[1]/"plugins/mediaIntegrity/mediaIntegrity.py")
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)

class MediaReview(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/"media";self.root.mkdir()
        self.store=p.Store(str(Path(self.tmp.name)/"state"));self.addCleanup(self.store.close)
        self.store.db.execute("INSERT INTO runs VALUES(?,?,?,?,1,0,1,0,1,0)",("full","run",json.dumps([str(self.root)]),p.now()))
        self.f=self.root/"test.jpg";self.f.write_bytes(b"\x89PNG\r\n\x1a\n"+b"dummy")
        self.store.put("full",os.fsencode(self.f),self.f.stat(),"DECODE_REVIEW","test error","run")
        self.row=p.review_results(self.store.directory,{"mode":"full"})["rows"][0]
    def request(self,**kwargs):
        return p.review_media(self.store.directory,{"mode":"full","key":self.row["key"],"token":self.row["token"],**kwargs},{"desktopMappings":str(self.root)+"=Z:/media"})
    def test_original_bytes_and_mapping(self):
        data=self.request(include_image=True)
        self.assertTrue(data["available"])
        self.assertEqual(data["mime"],"image/png")
        self.assertEqual(base64.b64decode(data["base64"]),self.f.read_bytes())
        self.assertEqual(data["desktop_path"].replace(chr(92),"/"),"Z:/media/test.jpg")
        self.assertNotIn("base64",self.request())
        self.assertEqual(p.review_results(self.store.directory,{"mode":"full"})["matching"],1)
    def test_modified_stale_and_symlink(self):
        self.f.write_bytes(b"new contents")
        self.assertFalse(self.request(include_image=True)["available"])
        self.f.unlink();self.f.symlink_to(Path(self.tmp.name)/"outside")
        self.assertFalse(self.request(include_image=True)["available"])
        with self.assertRaises(ValueError): self.request(token="0"*64)
        with self.assertRaises(ValueError): self.request(key=os.fsencode("/etc/passwd").hex())
    def test_limit_and_unsafe_type(self):
        self.f.write_bytes(b"<svg></svg>")
        self.store.put("full",os.fsencode(self.f),self.f.stat(),"DECODE_REVIEW","bad","run")
        self.row=p.review_results(self.store.directory,{"mode":"full"})["rows"][0]
        self.assertNotIn("base64",self.request(include_image=True))
        with self.f.open("wb") as f: f.truncate(p.PREVIEW_LIMIT+1)
        self.store.put("full",os.fsencode(self.f),self.f.stat(),"DECODE_REVIEW","big","run")
        self.row=p.review_results(self.store.directory,{"mode":"full"})["rows"][0]
        self.assertIn("limit",self.request(include_image=True)["message"])

if __name__=="__main__":unittest.main()
