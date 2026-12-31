"""Hardware path tests using deterministic fake executables, no GPU required."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import sys
import subprocess
import time
import unittest
import zipfile
from unittest.mock import patch

spec=importlib.util.spec_from_file_location("integrity_gpu",Path(__file__).resolve().parents[1]/"plugins/mediaIntegrity/mediaIntegrity.py")
p=importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)

class API:
    def objects(self,kind,roots):
        return []

class GPUWorkers(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)
        self.root=self.base/"media";self.root.mkdir()
        self.store=p.Store(str(self.base/"state"));self.addCleanup(self.store.close)
        self.probe=self.base/"probe"
        self.probe.write_text('#!/usr/bin/env python3\nimport json\nprint(json.dumps({"streams":[{"codec_type":"video","codec_name":"h264","pix_fmt":"yuv420p"}],"format":{"duration":"1"}}))\n')
        self.probe.chmod(0o755)
        self.decoder=self.base/"decoder"
        self.decoder.write_text('''#!/usr/bin/env python3
import sys,time,json,sqlite3
from pathlib import Path
args=sys.argv[1:]
root=Path(__file__).parent
if "-i" in args and args[args.index("-i")+1]=="color=s=64x64": sys.exit(0)
name=Path(args[args.index("-i")+1]).name
method="cpu"
if "-hwaccel" in args:
    method=args[args.index("-hwaccel")+1]
    assert args[args.index("-hwaccel_output_format")+1]==method
    if "-pix_fmt" in args:
        assert args[args.index("-pix_fmt")+1]=="+"+method
        assert "-vf" not in args
        if name.startswith("retrydownload"):
            print("Hardware resident rejected",file=sys.stderr);sys.exit(1)
    else:
        assert args[args.index("-vf")+1]=="hwdownload,format="+("p010le" if name.startswith("tenbit") else "nv12")
    (root/("started-"+method)).touch()
    if name.startswith("zfallback"):
        print("Unsupported profile",file=sys.stderr);sys.exit(1)
    if name.startswith("pair"):
        other="cuda" if method=="vaapi" else "vaapi"
        end=time.monotonic()+5
        while not (root/("started-"+other)).exists() and time.monotonic()<end: time.sleep(.02)
        if not (root/("started-"+other)).exists():
            print("No parallel peer",file=sys.stderr);sys.exit(1)
if name.startswith("triple"):
    (root/("triple-"+method)).touch()
    end=time.monotonic()+5
    while time.monotonic()<end:
        if all((root/("triple-"+m)).exists() for m in ("vaapi","cuda","cpu")):
            with sqlite3.connect(str(root/"state"/"integrity.sqlite3")) as db:
                row=db.execute("SELECT state FROM scan_progress WHERE mode='full'").fetchone()
                state=json.loads(row[0])
                if state.get("cpu_video_active") and len(state.get("gpu_active",{}))==2:
                    (root/("observed-"+method)).touch()
        if all((root/("observed-"+m)).exists() for m in ("vaapi","cuda","cpu")): break
        time.sleep(.02)
    else:
        print("Missing simultaneous CPU and GPU assignments",file=sys.stderr);sys.exit(1)
print("frame=30\\nout_time_us=1000000\\nprogress=end")
''')
        self.decoder.chmod(0o755)
        self.devices={"intel":"/dev/dri/renderD128","nvidia":"0"}

    def add(self,name,data=b"readable"):
        path=self.root/name;path.write_bytes(data);return path

    def scan(self,action="full",gpus=(),patterns=None,cpu_video=False,archive_worker=False):
        return p.scan(self.store,[str(self.root)],API(),action,str(self.probe),str(self.decoder),
                      2,0,gpus=gpus,devices=self.devices,patterns=patterns,cpu_video=cpu_video,archive_worker=archive_worker)

    def test_both_workers_fallback_and_cpu_recheck(self):
        self.add("pair1.mp4");self.add("pair2.mp4");self.add("zfallback.mp4")
        self.add("empty.jpg",b"");self.add(".nogallery",b"")
        result=self.scan(gpus=("intel","nvidia"))
        self.assertEqual(result["results"]["DECODE_OK_VAAPI"],1)
        self.assertEqual(result["results"]["DECODE_OK_CUDA"],1)
        self.assertEqual(result["results"]["DECODE_OK"],1)
        self.assertEqual(result["results"]["IGNORED_MARKER"],1)
        self.assertEqual(result["flagged"],1)
        state=p.scan_progress_results(self.store.directory)["scans"]["full"]
        self.assertEqual(state["decoder_counts"],{"fallback":1,"intel":1,"nvidia":1})
        self.assertEqual(state["gpu_active"],{})
        # A software scan won't treat hardware-only successes as strict passes.
        result=self.scan()
        self.assertEqual(result["results"]["DECODE_OK"],3)
        state=p.scan_progress_results(self.store.directory)["scans"]["full"]
        self.assertEqual(state["checked"],2)
        self.assertEqual(state["reused"],3)

    def test_three_parallel_video_workers(self):
        for i in range(3): self.add(f"triple{i}.mp4")
        result=self.scan(gpus=("intel","nvidia"),cpu_video=True)
        self.assertEqual(result["results"],{"DECODE_OK":1,"DECODE_OK_CUDA":1,"DECODE_OK_VAAPI":1})
        state=p.scan_progress_results(self.store.directory)["scans"]["full"]
        self.assertEqual(set(state["video_requested"]),{"cpu","intel","nvidia"})
        self.assertEqual(set(state["video_workers"]),{"cpu","intel","nvidia"})
        self.assertEqual(state["decoder_counts"],{"intel":1,"nvidia":1,"cpu_video":1})
        self.assertEqual(state["gpu_active"],{})
        self.assertIsNone(state["cpu_video_active"])

    def test_zip_priority_overlap_video_assist_and_resume(self):
        for name in ("z-gallery.ZIP","a-gallery.cbz"):
            with zipfile.ZipFile(self.root/name,"w") as z:
                z.writestr("entry.txt","hello")
        for i in range(5): self.add(f"video{i}.mp4")
        self.add("other.txt",b"other")
        # A child wrapper uses the real media checker, plus a deterministic
        # barrier proving that ZIP and video tasks coexist and that the ZIP
        # worker takes a video only after both archives have passed.
        wrapper=self.base/"worker.py"
        wrapper.write_text(f"""
import importlib.util,json,sys,time
from pathlib import Path
spec=importlib.util.spec_from_file_location("plugin",{str(Path(p.__file__).resolve())!r})
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
payload=json.load(sys.stdin)
slot=payload["telemetry"][3]
kind=payload["args"][1]
root=Path({str(self.base)!r})
def wait_for(predicate):
    end=time.monotonic()+8
    while not predicate() and time.monotonic()<end: time.sleep(.02)
    if not predicate(): raise RuntimeError("Scheduling overlap or priority not observed")
if slot=="archive" and kind=="archive":
    wait_for(lambda: (root/"video-active").exists())
    result=p.media_worker(payload)
    assert result[0]=="ARCHIVE_CRC_OK"
    (root/("passed-"+Path(payload["args"][0]).suffix.lower())).touch()
elif slot=="archive" and kind=="video":
    assert (root/"passed-.zip").exists() and (root/"passed-.cbz").exists()
    (root/"archive-assisted").touch()
    result=p.media_worker(payload)
elif kind=="video":
    (root/"video-active").touch()
    wait_for(lambda: (root/"archive-assisted").exists())
    result=p.media_worker(payload)
else:
    result=p.media_worker(payload)
print(json.dumps(result),flush=True)
""")
        with patch.object(p,"__file__",str(wrapper)):
            result=self.scan(gpus=("intel",),cpu_video=True,archive_worker=True)
            state=p.scan_progress_results(self.store.directory)["scans"]["full"]
            self.assertEqual(state["checked"],8)
            self.assertEqual(result["results"]["ARCHIVE_CRC_OK"],2)
            self.assertEqual(state["decoder_counts"]["archive_crc"],2)
            self.assertGreaterEqual(state["decoder_counts"]["archive_video"],1)
            self.assertTrue(state["archive_worker"])
            self.assertIsNone(state["archive_active"])
            self.assertEqual(state["gpu_active"],{})
            self.assertIsNone(state["cpu_video_active"])
            self.assertTrue((self.base/"archive-assisted").exists())
            self.scan(gpus=("intel",),cpu_video=True,archive_worker=True)
            resumed=p.scan_progress_results(self.store.directory)["scans"]["full"]
            self.assertEqual(resumed["checked"],0)
            self.assertEqual(resumed["reused"],8)

    def test_adaptive_priority_uses_percentages_and_available_work(self):
        types=p.empty_file_types()
        for kind,found,processed in (("video",100,10),("image",1000,50),("audio",10,2),("other",50,50),("archive",5,0)):
            types[kind].update(found=found,processed=processed)
        self.assertEqual(p.adaptive_kind(types,p.FILE_KINDS),"image")
        self.assertEqual(p.adaptive_kind(types,("video","audio","archive")),"video")
        types["image"]["processed"]=100
        self.assertEqual(p.adaptive_kind(types,p.FILE_KINDS),"video")
        self.assertIsNone(p.adaptive_kind(types,("archive",)))

    def test_adaptive_worker_assists_audio_when_video_is_assigned(self):
        self.add("video.mp4")
        for i in range(3): self.add(f"audio{i}.mp3")
        with zipfile.ZipFile(self.root/"gallery.zip","w") as z:
            z.writestr("entry.txt","hello")
        wrapper=self.base/"adaptive-worker.py"
        wrapper.write_text(f"""
import importlib.util,json,sys,time
from pathlib import Path
spec=importlib.util.spec_from_file_location("plugin",{str(Path(p.__file__).resolve())!r})
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
payload=json.load(sys.stdin)
slot=payload["telemetry"][3]
kind=payload["args"][1]
root=Path({str(self.base)!r})
name=Path(payload["args"][0]).name
marker=root/("seen-"+name)
assert not marker.exists(), "duplicate assignment"
marker.touch()
if slot=="archive" and kind=="archive":
    result=p.media_worker(payload)
    assert result[0]=="ARCHIVE_CRC_OK"
    (root/"archive-passed").touch()
elif slot=="archive":
    assert kind=="audio" and (root/"archive-passed").exists()
    (root/"audio-assist").touch()
    result=p.media_worker(payload)
else:
    end=time.monotonic()+8
    while not (root/"audio-assist").exists() and time.monotonic()<end: time.sleep(.02)
    assert (root/"audio-assist").exists(), "adaptive worker did not assist audio"
    result=p.media_worker(payload)
print(json.dumps(result),flush=True)
""")
        with patch.object(p,"__file__",str(wrapper)):
            self.scan(cpu_video=True,archive_worker=True)
        state=p.scan_progress_results(self.store.directory)["scans"]["full"]
        self.assertEqual(state["checked"],5)
        self.assertEqual(state["file_types"]["audio"]["processed"],3)
        self.assertEqual(state["decoder_counts"]["archive_crc"],1)
        self.assertGreaterEqual(state["decoder_counts"]["adaptive_audio"],1)
        self.assertTrue((self.base/"audio-assist").exists())
        self.assertEqual(len(list(self.base.glob("seen-*"))),5)

    def test_nvdec_native_formats_and_unknown_fallback(self):
        path=self.add("tenbit.mp4")
        self.probe.write_text(self.probe.read_text().replace("yuv420p","yuv420p10le"))
        result=p.media_check(str(path),"video",str(self.probe),str(self.decoder),2,0,"nvidia",self.devices)
        self.assertEqual(result[0],"DECODE_OK_CUDA")
        self.probe.write_text(self.probe.read_text().replace("yuv420p10le","unknown"))
        result=p.media_check(str(path),"video",str(self.probe),str(self.decoder),2,0,"nvidia",self.devices)
        self.assertEqual(result[0],"DECODE_OK")
        self.assertIn("No known NVDEC download format",result[1])

    def test_resident_qsv_and_download_retry(self):
        for gpu in ("intel","nvidia"):
            path=self.add("resident.mp4")
            settings={**self.devices,"intel_backend":"qsv","resident":True}
            status,detail=p.media_check(str(path),"video",str(self.probe),str(self.decoder),2,0,gpu,settings)
            self.assertEqual(status,"DECODE_OK_QSV" if gpu=="intel" else "DECODE_OK_CUDA")
            self.assertIn("GPU-resident frames",detail)
            path=self.add("retrydownload.mp4")
            status,detail=p.media_check(str(path),"video",str(self.probe),str(self.decoder),2,0,gpu,settings)
            self.assertIn("Explicit frame download",detail)
            self.assertIn("Resident retry:",detail)
            path=self.add("zfallback.mp4")
            status,detail=p.media_check(str(path),"video",str(self.probe),str(self.decoder),2,0,gpu,settings)
            self.assertEqual(status,"DECODE_OK")
            self.assertIn("Software fallback",detail)
        self.assertEqual(p.hardware_diagnostics(b"libva info: benign\n[decoder] corruption\n"),b"[decoder] corruption")

    def test_logical_throughput_and_rolling_across_files(self):
        # One completed file and one in progress, with an idle CPU.
        state=dict(active=True,check_started=100,media_elapsed=60,
                   worker_stats={"intel":{"bytes":1000,"files":1,"samples":[[130,300],[150,1000]]},
                                 "cpu":{"bytes":600,"files":2,"samples":[[110,600]]}},
                   gpu_active={"intel":{"started":150,"work_bytes":400,"work_samples":[[155,200],[160,400]],
                                        "stage_started":150,"stage_samples":[[155,20],[160,40]],"done":40}})
        p.throughput_snapshot(state,160)
        intel=state["throughput_workers"]["intel"]
        self.assertAlmostEqual(intel["current_bps"],40)
        self.assertAlmostEqual(intel["recent_bps"],1100/30)
        self.assertAlmostEqual(intel["average_bps"],1400/60)
        self.assertAlmostEqual(state["throughput"]["average_bps"],2000/60)
        self.assertEqual(state["throughput_workers"]["cpu"]["recent_bps"],0)
        self.assertEqual(state["gpu_active"]["intel"]["recent_speed"],4)
        reporter=p.WorkerProgress(self.store.directory,"full","run","intel","token",1000,"video")
        reporter("reading",done=1000,total=1000,unit="bytes")
        self.assertEqual(reporter.state["work_bytes"],500)
        reporter("hardware",done=90,total=100,unit="seconds")
        self.assertEqual(reporter.state["work_bytes"],950)
        reporter("fallback",done=0,total=100,unit="seconds")
        self.assertEqual(reporter.state["work_bytes"],950)
        reporter("fallback",done=100,total=100,unit="seconds")
        self.assertEqual(reporter.state["work_bytes"],1000)
        self.add("test.mp4",b"1234567890")
        self.scan(gpus=("intel",))
        state=p.scan_progress_results(self.store.directory)["scans"]["full"]
        self.assertEqual(state["throughput"]["work_bytes"],10)
        self.assertEqual(state["throughput_workers"]["intel"]["files"],1)
        self.scan(gpus=("intel",))
        state=p.scan_progress_results(self.store.directory)["scans"]["full"]
        self.assertEqual(state["throughput"]["work_bytes"],0)
        self.assertEqual(state["throughput_workers"]["intel"]["files"],0)

    def test_worker_progress_assignment_and_fallback(self):
        reporter=p.WorkerProgress(self.store.directory,"full","run","nvidia","assignment")
        reporter.created-=2
        reporter("reading",done=32,total=64,unit="bytes")
        assigned={"token":"assignment","size":64}
        snapshot=p.worker_progress_snapshot(self.store.directory,"full","run","nvidia",assigned)
        self.assertEqual(snapshot["done"],32)
        self.assertEqual(snapshot["size"],64)
        self.assertEqual(p.worker_progress_snapshot(self.store.directory,"full","run","nvidia",{"token":"next"}),{"token":"next"})
        reporter("hardware",done=2,total=4,unit="seconds",method="nvidia",speed=2)
        reporter("fallback",done=0,total=4,unit="seconds",method="cpu",reason="test error")
        reporter.last-=2
        reporter("fallback",done=3,total=4,unit="seconds",method="cpu",speed=3)
        snapshot=p.worker_progress_snapshot(self.store.directory,"full","run","nvidia",assigned)
        self.assertEqual(snapshot["stage"],"fallback")
        self.assertEqual(snapshot["method"],"cpu")
        self.assertEqual(snapshot["done"],3)
        self.assertEqual(snapshot["reason"],"test error")

    def test_streaming_progress_errors_and_timeout(self):
        reports=[]
        script='import sys,time; print("frame=10\\nout_time_us=500000\\nspeed=2x\\nprogress=continue",flush=True); time.sleep(.1); print("frame=20\\nout_time_us=1000000\\nspeed=4x\\nprogress=end",flush=True); sys.stderr.write("error"*20000); sys.exit(1)'
        code,errors,metrics=p.decode_command([sys.executable,"-c",script],5,lambda *args:reports.append(args),1)
        self.assertEqual(code,1)
        self.assertEqual(metrics,{"frame":20,"out_time_us":1000000})
        self.assertEqual(reports,[(.5,1,2.0),(1,1,4.0)])
        self.assertTrue(errors.startswith(b"error"))
        self.assertLessEqual(len(errors),8192)
        start=time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            p.decode_command([sys.executable,"-c","import time;time.sleep(20)"],.1)
        self.assertLess(time.monotonic()-start,3)

    def test_torrent_placeholders_and_maintenance(self):
        self.add("empty.jpg.!qB",b"")
        self.add("partial.mp4.!QB",b"incomplete")
        self.add("unreadable.jpg.!qb",b"data")
        self.add("missing.jpg.!qb",b"")
        self.add("empty.jpg",b"")
        self.add("unrelated.qb",b"")
        self.add("not.!qb.tmp",b"")
        for mode in ("quick","full"):
            result=self.scan(mode,patterns=("*",))
            self.assertEqual(result["results"]["TORRENT_EMPTY"],2)
            self.assertEqual(result["results"]["TORRENT_PARTIAL"],2)
            self.assertEqual(result["results"]["ZERO_BYTES"],1)
            self.assertEqual(result["results"]["IGNORED_MARKER"],2)
            db=self.store.db
            # Simulate saved pre-upgrade findings, including real accessibility errors.
            db.execute("UPDATE records SET status='ZERO_BYTES' WHERE mode=? AND path=?",(mode,os.fsencode(self.root/"empty.jpg.!qB")))
            db.execute("UPDATE records SET status='READ_OK_UNVERIFIED' WHERE mode=? AND path=?",(mode,os.fsencode(self.root/"partial.mp4.!QB")))
            db.execute("UPDATE records SET status='UNREADABLE' WHERE mode=? AND path=?",(mode,os.fsencode(self.root/"unreadable.jpg.!qb")))
            db.execute("UPDATE records SET status='MISSING' WHERE mode=? AND path=?",(mode,os.fsencode(self.root/"missing.jpg.!qb")))
            db.commit()
        saved=self.store.db.execute("SELECT mode,path,stamp,size,checked,seen FROM records ORDER BY mode,path").fetchall()
        with patch.object(p,"inspect",side_effect=AssertionError("No media inspection")),patch.object(p,"scan",side_effect=AssertionError("No enumeration")):
            self.assertEqual(p.reclassify_markers(self.store,("*",))["reclassified"],4)
            self.assertEqual(p.reclassify_markers(self.store,("*",))["reclassified"],0)
        self.assertEqual(saved,self.store.db.execute("SELECT mode,path,stamp,size,checked,seen FROM records ORDER BY mode,path").fetchall())
        for mode in ("quick","full"):
            review=p.review_results(self.store.directory,{"mode":mode,"filter":"review"})
            self.assertEqual({r["status"] for r in review["rows"]},{"ZERO_BYTES","UNREADABLE","MISSING"})
            torrents=p.review_results(self.store.directory,{"mode":mode,"filter":"torrent"})
            self.assertEqual(torrents["matching"],2)
            self.assertEqual({r["status"] for r in torrents["rows"]},{"TORRENT_EMPTY","TORRENT_PARTIAL"})
            self.assertTrue(all(not r["reviewable"] for r in torrents["rows"]))
            self.assertEqual(p.review_results(self.store.directory,{"mode":mode,"filter":"torrent","statuses":["TORRENT_PARTIAL"]})["matching"],1)
        self.assertEqual((self.root/"partial.mp4.!QB").read_bytes(),b"incomplete")

    def test_torrent_resume_migrates_old_results(self):
        for name,data,status in (("file.jpg.!qB",b"","ZERO_BYTES"),("file.mp4.!qb",b"partial","READ_OK_UNVERIFIED")):
            path=self.add(name,data)
        self.scan("quick")
        db=self.store.db
        db.execute("UPDATE records SET status=CASE WHEN size=0 THEN 'ZERO_BYTES' ELSE 'READ_OK_UNVERIFIED' END")
        db.commit()
        result=self.scan("quick")
        self.assertEqual(result["results"],{"TORRENT_EMPTY":1,"TORRENT_PARTIAL":1})
        state=p.scan_progress_results(self.store.directory)["scans"]["quick"]
        self.assertEqual(state["checked"],2)
        self.scan("quick")
        self.assertEqual(p.scan_progress_results(self.store.directory)["scans"]["quick"]["reused"],2)

    def test_reclassify_no_media_reads(self):
        self.add(".nogallery",b"");self.add("empty.mp4",b"");self.add(".custom",b"")
        self.scan("quick",patterns=())
        result=p.reclassify_markers(self.store,(".nogallery",".custom","*.mp4"))
        self.assertEqual(result["reclassified"],2)
        review=p.review_results(self.store.directory,{"mode":"quick","filter":"review"})
        self.assertEqual(review["matching"],1)
        self.assertTrue(review["rows"][0]["path"].endswith("empty.mp4"))
        self.assertEqual(review["scan"]["counts"]["IGNORED_MARKER"],2)
        self.assertEqual(p.reclassify_markers(self.store,())["reclassified"],2)

if __name__=="__main__":
    unittest.main()
