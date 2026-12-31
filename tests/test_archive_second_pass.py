"""Unlimited, non-extracting archive second pass and revision-bound diagnostics."""
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock
import zipfile

spec=importlib.util.spec_from_file_location("integrity_archive_second",Path(__file__).resolve().parents[1]/"plugins/mediaIntegrity/mediaIntegrity.py")
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)

def make_zip(path,bad=False):
    with zipfile.ZipFile(path,"w",compression=zipfile.ZIP_STORED) as archive:
        for i in range(3):
            archive.writestr(f"member{i}.jpg",f"unique-payload-{i}".encode())
    if bad:
        data=path.read_bytes()
        for i in (0,2):
            data=data.replace(f"unique-payload-{i}".encode(),f"broken-payload-{i}".encode())
        path.write_bytes(data)

class ArchiveSecondPass(unittest.TestCase):
    def test_continues_past_multiple_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"damaged.zip";make_zip(path,True)
            original=path.read_bytes();errors=[]
            result,detail,stats=p.tolerant_archive(path,lambda *v:errors.append(v))
            self.assertEqual(result,"FAILED",detail)
            self.assertEqual((stats["total"],stats["passed"],stats["failed"],stats["unverified"]),(3,1,2,0))
            self.assertEqual([v[0] for v in errors],[1,3])
            self.assertTrue(all("CRC" in v[3] for v in errors))
            self.assertEqual(path.read_bytes(),original)
            path.write_bytes(b"not zip")
            result,_,stats=p.tolerant_archive(path)
            self.assertEqual(result,"FAILED")
            self.assertIsNone(stats["total"])

    def test_limits_only_on_first_pass(self):
        entry=zipfile.ZipInfo("empty");entry.CRC=0
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"large.zip";make_zip(path)
            fake=MagicMock()
            fake.__enter__.return_value=fake
            fake.infolist.return_value=[entry]*100001
            fake.open=lambda entry:io.BytesIO(b"")
            with patch.object(p.zipfile,"ZipFile",return_value=fake):
                self.assertEqual(p.inspect(str(path),path.stat(),"archive","full","probe","ffmpeg",2,0)[0],"UNSUPPORTED_MEDIA")
                result,detail,stats=p.tolerant_archive(path)
                self.assertEqual(result,"COMPLETE",detail)
                self.assertEqual(stats["passed"],100001)
            entry.file_size=11*1024**3
            class LargeReader:
                def __init__(self): self.remaining=entry.file_size
                def __enter__(self): return self
                def __exit__(self,*args): pass
                def read(self,n):
                    size=min(self.remaining,n)
                    self.remaining-=size
                    return block if size==len(block) else block[:size]
            block=b"x"*p.BLOCK
            fake.infolist.return_value=[entry]
            fake.open=lambda entry:LargeReader()
            with patch.object(p.zipfile,"ZipFile",return_value=fake):
                self.assertEqual(p.inspect(str(path),path.stat(),"archive","full","probe","ffmpeg",2,0)[0],"UNSUPPORTED_MEDIA")
                self.assertEqual(p.tolerant_archive(path)[0],"COMPLETE")

    def test_unverified_members(self):
        encrypted=zipfile.ZipInfo("encrypted");encrypted.flag_bits=1
        good=zipfile.ZipInfo("good");good.CRC=0
        fake=MagicMock()
        fake.__enter__.return_value=fake
        fake.infolist.return_value=[encrypted,good]
        fake.open.side_effect=lambda entry:io.BytesIO(b"")
        with patch.object(p.zipfile,"ZipFile",return_value=fake):
            result,_,stats=p.tolerant_archive("fake")
            self.assertEqual(result,"INCONCLUSIVE")
            self.assertEqual((stats["passed"],stats["unverified"]),(1,1))

    def test_storage_filters_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"media";root.mkdir()
            store=p.Store(str(Path(tmp)/"state"))
            try:
                db=store.db
                db.execute("INSERT INTO runs VALUES(?,?,?,?,1,0,1,0,2,0)",("full","run",json.dumps([str(root)]),p.now()))
                for name,bad in [("broken.zip",True),("large.cbz",False)]:
                    f=root/name;make_zip(f,bad)
                    store.put("full",os.fsencode(f),f.stat(),"ARCHIVE_REVIEW" if bad else "UNSUPPORTED_MEDIA","original archive finding","run")
                def review(which="review"):
                    return p.review_results(store.directory,{"mode":"full","filter":which})
                self.assertEqual(review()["scan"]["tolerant_counts"],{"PENDING":2})
                original=db.execute("SELECT * FROM records").fetchall()
                result=p.run_tolerant_review(store,"probe","ffmpeg",2,0)
                self.assertEqual(result["results"],{"FAILED":1,"COMPLETE":1})
                self.assertEqual(original,db.execute("SELECT * FROM records").fetchall())
                self.assertEqual(review()["matching"],2)
                row=review("priority")["rows"][0]
                self.assertEqual(row["second_pass"]["archive"]["failed"],2)
                request={"key":row["key"],"token":row["token"]}
                self.assertEqual([r["index"] for r in p.archive_findings(store.directory,request)["rows"]],[1,3])
                self.assertIn("member2.jpg",Path(result["archive_report"]).read_text())
                self.assertEqual(p.run_tolerant_review(store,"probe","ffmpeg",2,0)["checked"],0)
                db.execute("UPDATE records SET detail='changed finding' WHERE path=?",(os.fsencode(root/"broken.zip"),));db.commit()
                with self.assertRaisesRegex(ValueError,"changed"):
                    p.archive_findings(store.directory,request)
                self.assertEqual(review("tolerant_pending")["matching"],1)
            finally:
                store.close()

if __name__=="__main__": unittest.main()
