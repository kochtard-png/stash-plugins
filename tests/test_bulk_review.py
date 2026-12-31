"""Bulk acknowledgements must bind to current results and filtered run."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
spec=importlib.util.spec_from_file_location("integrity_bulk",Path(__file__).resolve().parents[1]/"plugins/mediaIntegrity/mediaIntegrity.py")
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)

class BulkReview(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=p.Store(self.tmp.name);self.addCleanup(self.store.close)
        db=self.store.db
        db.execute("INSERT INTO runs VALUES(?,?,?,?,1,0,1,0,65,0)",("quick","run",json.dumps(["/data"]),p.now()))
        for i in range(65):
            raw=f"/data/{'folder' if i<40 else 'other'}/{i:02}.jpg".encode()
            db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?)",("quick",raw,"stamp",0,"image","ZERO_BYTES","Empty",p.now(),"run"))
        db.commit()
    def review(self,**args):
        return p.review_results(self.store.directory,{"mode":"quick",**args})
    def bulk(self,**args):
        return p.bulk_review(self.store.directory,{"mode":"quick",**args})
    def test_selected_and_stale(self):
        data=self.review(page_size=100)
        self.assertEqual(len(data["rows"]),65)
        selections=[{"key":r["key"],"token":r["token"]} for r in data["rows"][:3]]
        self.store.db.execute("UPDATE records SET detail='Changed' WHERE path=?",(bytes.fromhex(selections[1]["key"]),));self.store.db.commit()
        result=self.bulk(action="set_reviews",items=selections,acknowledged=True)
        self.assertEqual(result,{"acknowledged":True,"changed":2,"stale":1})
        self.assertEqual(self.review(filter="reviewed")["matching"],2)
        self.assertEqual(self.review(page_size=25,page=3)["page"],3)
        result=self.bulk(action="set_reviews",items=selections,acknowledged=False)
        self.assertEqual(result["changed"],2)
        self.assertEqual(self.review(filter="reviewed")["matching"],0)
    def test_filtered_and_count_guard(self):
        args=dict(action="set_matching_reviews",search="folder",run="run",acknowledged=True)
        with self.assertRaisesRegex(ValueError,"Matching findings changed"):
            self.bulk(**args,expected=39)
        self.assertEqual(self.review(filter="reviewed")["matching"],0)
        self.assertEqual(self.bulk(**args,expected=40)["changed"],40)
        self.assertEqual(self.review(filter="reviewed")["matching"],40)
        self.assertEqual(self.review()["matching"],25)
        with self.assertRaisesRegex(ValueError,"Scan changed"):
            self.bulk(action="set_matching_reviews",search="",run="old",expected=40,acknowledged=False)
        self.assertEqual(self.bulk(action="set_matching_reviews",search="folder",run="run",expected=40,acknowledged=False)["changed"],40)
        self.assertEqual(self.review()["matching"],65)

    def test_status_toggles_and_hide_reviewed(self):
        db=self.store.db
        db.execute("UPDATE records SET status='DECODE_REVIEW' WHERE path IN (?,?)",(b"/data/folder/00.jpg",b"/data/folder/01.jpg"))
        db.execute("UPDATE records SET status='READ_OK_UNVERIFIED' WHERE path=?",(b"/data/folder/02.jpg",))
        db.commit()
        self.assertEqual(self.review(filter="all",statuses=["DECODE_REVIEW","READ_OK_UNVERIFIED"])["matching"],3)
        self.assertEqual(self.review(statuses=["DECODE_REVIEW","READ_OK_UNVERIFIED"])["matching"],2)
        self.assertEqual(self.review(statuses=[])["matching"],64)
        args=dict(action="set_matching_reviews",search="",run="run",acknowledged=True,statuses=["DECODE_REVIEW"])
        with self.assertRaisesRegex(ValueError,"Matching findings changed"):
            self.bulk(**args,expected=64)
        self.assertEqual(self.bulk(**args,expected=2)["changed"],2)
        self.assertEqual(self.review(filter="all",statuses=["DECODE_REVIEW"],hide_reviewed=True)["matching"],0)
        self.assertEqual(self.review(filter="all",statuses=["DECODE_REVIEW"],hide_reviewed=False)["matching"],2)
        self.assertEqual(self.review(filter="all",statuses=["DECODE_REVIEW","READ_OK_UNVERIFIED"],hide_reviewed=True)["matching"],1)
        self.assertEqual(self.review(filter="reviewed",statuses=["DECODE_REVIEW"])["matching"],2)
        self.assertEqual(self.review()["matching"],62)
        self.assertEqual(self.review()["scan"]["flagged"],64)
        with self.assertRaisesRegex(ValueError,"Invalid result status"):
            self.review(statuses=["unknown"])
        with self.assertRaisesRegex(ValueError,"Invalid hide-reviewed"):
            self.review(hide_reviewed="true")
        self.assertEqual(self.bulk(action="set_matching_reviews",search="",run="run",acknowledged=False,statuses=["DECODE_REVIEW"],expected=2)["changed"],2)

if __name__=="__main__": unittest.main()
