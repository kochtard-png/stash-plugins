"""Hardware path tests using deterministic fake executables, no GPU required."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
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
        self.probe.write_text('#!/usr/bin/env python3\nimport json\nprint(json.dumps({"streams":[{"codec_type":"video","codec_name":"h264"}],"format":{"duration":"1"}}))\n')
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
