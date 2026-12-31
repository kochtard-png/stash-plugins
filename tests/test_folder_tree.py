"""Lazy folder summaries and exact directory-scoped review/bulk actions."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
spec=importlib.util.spec_from_file_location("integrity_folders",Path(__file__).resolve().parents[1]/"plugins/mediaIntegrity/mediaIntegrity.py")
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)

class FolderTree(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=p.Store(self.tmp.name);self.addCleanup(self.store.close)
        self.store.db.execute("INSERT INTO runs VALUES(?,?,?,?,0,0,0,0,0,0)",("full","current",json.dumps(["/data","/pics"]),p.now()))
        for path,status,seen in [
            (b"/data/root.jpg","DECODE_OK","current"),
            (b"/data/Good/a.jpg","DECODE_OK","current"),
            (b"/data/Good/child/b.jpg","DECODE_REVIEW","current"),
            (b"/data/Goodness/c.jpg","DECODE_OK","current"),
            (b"/data/Recovered/x.mp4","DECODE_REVIEW","current"),
            (b"/data/Recovered/y.mp4","PROBE_REVIEW","current"),
            (b"/data/Recovered/old.mp4","DECODE_REVIEW","old"),
            (b"/data/\xff/raw.jpg","PROBE_REVIEW","current"),
            (b"/database/unrelated.jpg","DECODE_REVIEW","current"),
            (b"/pics/z.jpg","DECODE_OK","current")
        ]: self.add(path,status,seen)
        self.store.db.commit()
    def add(self,path,status,seen="current"):
        self.store.db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?)",("full",path,"stamp",100,"image",status,"detail",p.now(),seen))
    def tree(self,folder=b"",**args):
        return p.folder_tree(self.store.directory,{"mode":"full","run":"current","folder":folder.hex(),**args})
    def review(self,folder=b"",**args):
        return p.review_results(self.store.directory,{"mode":"full","folder":folder.hex(),**args})
    def test_roots_and_children(self):
        root=self.tree()["rows"]
        self.assertEqual([(x["path"],x["files"],x["flagged"],x["has_children"]) for x in root],[("/data",7,4,True),("/pics",1,0,False)])
        children=self.tree(b"/data")["rows"]
        self.assertEqual([x["key"] for x in children],[x.hex() for x in (b"/data/Good",b"/data/Goodness",b"/data/Recovered",b"/data/\xff")])
        self.assertEqual((children[0]["files"],children[0]["flagged"],children[0]["has_children"]),(2,1,True))
        self.assertEqual(self.tree(b"/data/Good")["rows"][0]["path"],"/data/Good/child")
        self.assertEqual(self.tree(b"/data/Recovered")["rows"],[])
        self.assertEqual(self.tree(b"/data",sort="flagged")["rows"][0]["path"],"/data/Recovered")
        self.assertEqual(self.tree(b"/data",sort="rate")["rows"][0]["path"],"/data/Recovered")
    def test_exact_filter_acknowledgement(self):
        self.assertEqual(self.review(b"/data/Good",filter="all")["matching"],2)
        self.assertEqual(self.review(b"/data/Good",filter="review")["matching"],1)
        args=dict(action="set_matching_reviews",mode="full",acknowledged=True,run="current",search="",folder=b"/data/Good".hex(),expected=1)
        self.assertEqual(p.bulk_review(self.store.directory,args)["changed"],1)
        self.assertEqual(self.review(b"/data/Good",filter="review")["matching"],0)
        self.assertEqual(self.review(b"/data/Recovered",filter="review")["matching"],2)
        self.assertEqual(self.tree(b"/data")["rows"][0]["pending"],0)
        self.assertEqual(self.tree(b"/data")["rows"][0]["reviewed"],1)
        self.assertEqual(self.tree(b"/data")["rows"][0]["flagged"],1)
    def test_bounds_stale_page(self):
        for path in (b"/database",b"/data/../pics",b"/data\x00"):
            with self.subTest(path=path),self.assertRaises(ValueError): self.tree(path)
        with self.assertRaises(ValueError): self.tree(run="old")
        for i in range(101):self.add(f"/data/many/{i:03d}/test.jpg".encode(),"DECODE_OK")
        self.store.db.commit()
        one=self.tree(b"/data/many")
        two=self.tree(b"/data/many",page=2)
        self.assertEqual(len(one["rows"]),100)
        self.assertTrue(one["has_more"])
        self.assertEqual(len(two["rows"]),1)
        self.assertFalse(two["has_more"])

if __name__=="__main__":unittest.main()
