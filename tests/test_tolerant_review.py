"""Preserve strict results and classify only revision-matched second passes."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
spec=importlib.util.spec_from_file_location("integrity_tolerant",Path(__file__).resolve().parents[1]/"plugins/mediaIntegrity/mediaIntegrity.py")
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)

def probe(duration="10",frames="250"):
    return subprocess.CompletedProcess([],0,json.dumps({"streams":[{"index":0,"codec_type":"video","duration":duration,"nb_frames":frames},{"index":1,"codec_type":"audio","duration":duration}],"format":{"duration":duration}}).encode(),b"")

class TolerantDecode(unittest.TestCase):
    def test_known_coverage_with_diagnostics(self):
        with patch.object(p,"command",return_value=probe()),patch.object(p,"decode_command",side_effect=[(0,b"recoverable error",{"out_time_us":10000000,"frame":250}),(0,b"",{"out_time_us":10000000})]) as decode:
            status,detail=p.tolerant_decode("/data/test.mp4","probe","ffmpeg",2,0)
            self.assertEqual(status,"COMPLETE")
            self.assertIn("recoverable error",detail)
            for call in decode.call_args_list:
                command=call.args[0]
                self.assertNotIn("-xerror",command)
                self.assertNotIn("explode",command)
            self.assertIn("0:0",decode.call_args_list[0].args[0])
            self.assertIn("0:1",decode.call_args_list[1].args[0])

    def test_failure_and_inconclusive(self):
        for response,expected in [
            ((1,b"invalid data",{"out_time_us":10000000,"frame":250}),"FAILED"),
            ((0,b"",{"out_time_us":3000000,"frame":250}),"FAILED"),
            ((0,b"",{"out_time_us":10000000,"frame":10}),"FAILED"),
            ((1,b"decoder not found",{}),"INCONCLUSIVE"),
            (subprocess.TimeoutExpired("ffmpeg",1),"INCONCLUSIVE"),
        ]:
            with self.subTest(expected=expected,response=response),patch.object(p,"command",return_value=probe()),patch.object(p,"decode_command",side_effect=[response]):
                self.assertEqual(p.tolerant_decode("/data/test.mp4","probe","ffmpeg",2,0)[0],expected)
        with patch.object(p,"command",return_value=probe("N/A","N/A")),patch.object(p,"decode_command",return_value=(0,b"",{"out_time_us":10000000,"frame":250})):
            self.assertEqual(p.tolerant_decode("/data/test.mp4","probe","ffmpeg",2,0)[0],"INCONCLUSIVE")
        with patch.object(p,"command",return_value=probe()),patch.object(p,"decode_command",return_value=(0,b"",{"out_time_us":10000000,"frame":250})):
            self.assertEqual(p.tolerant_decode("/data/VIDEO_TS/VTS_01_1.VOB","probe","ffmpeg",2,0)[0],"INCONCLUSIVE")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg unavailable")
    def test_real_synthetic_video_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=str(Path(tmp)/"synthetic.mp4")
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=size=96x64:rate=25","-f","lavfi","-i","sine=frequency=500","-t","2","-c:v","mpeg4","-c:a","aac",f],check=True)
            result,detail=p.tolerant_decode(f,"ffprobe","ffmpeg",2,30)
            self.assertEqual(result,"COMPLETE",detail)
            self.assertIn("audio",detail)

class SecondPassStorage(unittest.TestCase):
    def test_preservation_and_filters(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"media";root.mkdir()
            store=p.Store(str(Path(tmp)/"state"))
            try:
                db=store.db
                db.execute("INSERT INTO runs VALUES(?,?,?,?,1,0,1,0,5,0)",("full","run",json.dumps([str(root)]),p.now()))
                for name,status in [("a.mp4","DECODE_REVIEW"),("b.mp4","DECODE_REVIEW"),("c.mp4","PROBE_REVIEW"),("d.mp4","DECODE_REVIEW"),("e.jpg","ZERO_BYTES")]:
                    f=root/name;f.write_bytes(b"sample")
                    store.put("full",os.fsencode(f),f.stat(),status,"original diagnostic","run")
                def review(filter="review"):
                    return p.review_results(store.directory,{"mode":"full","filter":filter})
                self.assertEqual(review()["scan"]["tolerant_counts"],{"PENDING":4})
                old=db.execute("SELECT * FROM records ORDER BY path").fetchall()
                (root/"d.mp4").write_bytes(b"changed bytes")
                with patch.object(p,"tolerant_decode",side_effect=[("COMPLETE","recovered"),("FAILED","short"),("INCONCLUSIVE","unknown")]) as decode:
                    result=p.run_tolerant_review(store,"probe","ffmpeg",2,0)
                    self.assertEqual(result["checked"],4)
                    self.assertEqual(decode.call_count,3)
                    self.assertEqual(p.run_tolerant_review(store,"probe","ffmpeg",2,0)["checked"],0)
                self.assertEqual(old,db.execute("SELECT * FROM records ORDER BY path").fetchall())
                self.assertEqual(review()["matching"],5)
                self.assertEqual(review("priority")["matching"],4)
                self.assertEqual(review("tolerant_complete")["matching"],1)
                self.assertEqual(review("tolerant_failed")["matching"],1)
                self.assertEqual(review("tolerant_inconclusive")["matching"],2)
                self.assertEqual(review("tolerant_complete")["rows"][0]["second_pass"]["detail"],"recovered")
                self.assertTrue(Path(result["report"]).exists())
                db.execute("UPDATE records SET detail='new diagnostic' WHERE path=?",(os.fsencode(root/"a.mp4"),));db.commit()
                self.assertEqual(review("tolerant_pending")["matching"],1)
                self.assertEqual(review("priority")["matching"],5)
                db.execute("UPDATE runs SET completed=0");db.commit()
                with self.assertRaisesRegex(ValueError,"Complete a full"):
                    p.run_tolerant_review(store,"probe","ffmpeg",2,0)
            finally:
                store.close()

if __name__=="__main__": unittest.main()
