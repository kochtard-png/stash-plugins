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
import sys,time
from pathlib import Path
args=sys.argv[1:]
root=Path(__file__).parent
if "-init_hw_device" in args: sys.exit(0)
name=Path(args[args.index("-i")+1]).name
if "-hwaccel" in args:
    method=args[args.index("-hwaccel")+1]
    assert args[args.index("-hwaccel_output_format")+1]==method
    assert args[args.index("-vf")+1].startswith("hwdownload")
    if method=="cuda": assert args[args.index("-vf")+1]=="hwdownload,format="+("p010le" if name.startswith("tenbit") else "nv12")
    (root/("started-"+method)).touch()
    if name.startswith("zfallback"):
        print("Unsupported profile",file=sys.stderr);sys.exit(1)
    if name.startswith("pair"):
        other="cuda" if method=="vaapi" else "vaapi"
        end=time.monotonic()+5
        while not (root/("started-"+other)).exists() and time.monotonic()<end: time.sleep(.02)
        if not (root/("started-"+other)).exists():
            print("No parallel peer",file=sys.stderr);sys.exit(1)
print("frame=30\\nout_time_us=1000000\\nprogress=end")
''')
        self.decoder.chmod(0o755)
        self.devices={"intel":"/dev/dri/renderD128","nvidia":"0"}

    def add(self,name,data=b"readable"):
        path=self.root/name;path.write_bytes(data);return path

    def scan(self,action="full",gpus=(),patterns=None):
        return p.scan(self.store,[str(self.root)],API(),action,str(self.probe),str(self.decoder),
                      2,0,gpus=gpus,devices=self.devices,patterns=patterns)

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

    def test_nvdec_native_formats_and_unknown_fallback(self):
        path=self.add("tenbit.mp4")
        self.probe.write_text(self.probe.read_text().replace("yuv420p","yuv420p10le"))
        result=p.media_check(str(path),"video",str(self.probe),str(self.decoder),2,0,"nvidia",self.devices)
        self.assertEqual(result[0],"DECODE_OK_CUDA")
        self.probe.write_text(self.probe.read_text().replace("yuv420p10le","unknown"))
        result=p.media_check(str(path),"video",str(self.probe),str(self.decoder),2,0,"nvidia",self.devices)
        self.assertEqual(result[0],"DECODE_OK")
        self.assertIn("No known NVDEC download format",result[1])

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
