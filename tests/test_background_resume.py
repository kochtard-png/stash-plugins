"""Exercise real detached processes and same-run continuation with no real media."""
import http.server
import importlib.util
import json
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

PLUGIN=pathlib.Path(__file__).resolve().parents[1]/"plugins/mediaIntegrity/mediaIntegrity.py"
spec=importlib.util.spec_from_file_location("integrity_background",PLUGIN)
p=importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


class Continuation(unittest.TestCase):
    def test_original_run_and_no_prior_filesystem_checks_or_pause_export(self):
        with tempfile.TemporaryDirectory() as temp:
            base=pathlib.Path(temp)
            root=base/"media";root.mkdir()
            state=base/"state"
            for name in ("a.jpg","b.jpg","c.jpg"):
                (root/name).write_bytes(b"data")
            store=p.Store(str(state))
            try:
                inspected=[]
                def first(path,*args,**kwargs):
                    inspected.append(path)
                    if path.endswith("b.jpg"): raise p.PauseRequested()
                    return "READ_OK_UNVERIFIED","test"
                with patch.object(p,"inspect",first),patch.object(store,"export",side_effect=AssertionError("unexpected pause export")):
                    with self.assertRaises(p.PauseRequested):
                        p.scan(store,[str(root)],None,"quick",None,None,2,0,index_mode="none")
                original=store.run_id("quick")
                before=store.db.execute("SELECT checked,stamp FROM records WHERE path=?",(str(root/"a.jpg").encode(),)).fetchone()
                snapshot=p.scan_progress_results(str(state))["scans"]["quick"]
                self.assertEqual(snapshot["phase"],"paused")
                self.assertTrue(snapshot["can_continue"])
                self.assertEqual(snapshot["checked"],1)
                (root/"a.jpg").unlink() # deliberately changed; exact continuation must not revisit it
                (root/"new.jpg").write_bytes(b"new")
                inspected.clear()
                def remaining(path,*args,**kwargs):
                    inspected.append(path)
                    return "READ_OK_UNVERIFIED","test"
                with patch.object(p,"inventory",side_effect=AssertionError("unexpected inventory")),patch.object(p,"inspect",remaining):
                    result=p.scan(store,[str(root)],None,"quick",None,None,2,0,index_mode="none",continuing=True)
                self.assertEqual(store.run_id("quick"),original)
                self.assertEqual(inspected,[str(root/"b.jpg"),str(root/"c.jpg")])
                self.assertEqual(store.db.execute("SELECT checked,stamp FROM records WHERE path=?",(str(root/"a.jpg").encode(),)).fetchone(),before)
                self.assertTrue(result["complete"])
                self.assertEqual(store.db.execute("SELECT checked FROM runs WHERE mode='quick'").fetchone()[0],3)
            finally:store.close()


@unittest.skipUnless(hasattr(p.os,"pidfd_open") and hasattr(p.signal,"pidfd_send_signal"),"Linux pidfd required")
class Background(unittest.TestCase):
    def test_detached_launch_duplicate_pause_and_continue(self):
        with tempfile.TemporaryDirectory() as temp:
            base=pathlib.Path(temp)
            root=base/"media";root.mkdir()
            config=base/"config";config.mkdir()
            directory=config/"media-integrity"
            for name in ("a.mp4","b.mp4","c.mp4"):
                (root/name).write_bytes(b"test")
            probe=base/"probe"
            probe.write_text('#!/usr/bin/env python3\nimport json\nprint(json.dumps({"streams":[{"codec_type":"video","codec_name":"h264","pix_fmt":"yuv420p"}],"format":{"duration":"1"}}))\n')
            probe.chmod(0o755)
            decoder=base/"decode"
            decoder.write_text('#!/usr/bin/env python3\nimport sys,time\nfrom pathlib import Path\np=Path(sys.argv[sys.argv.index("-i")+1]); marker=p.parent.parent/"released"\nif p.name=="b.mp4" and not marker.exists():\n (p.parent.parent/"decoding").touch()\n while not marker.exists(): time.sleep(.05)\nprint("frame=1\\nout_time_us=1000000\\nprogress=end")\n')
            decoder.chmod(0o755)
            class Handler(http.server.BaseHTTPRequestHandler):
                def log_message(self,*_): pass
                def do_POST(self):
                    query=json.loads(self.rfile.read(int(self.headers["Content-Length"])))["query"]
                    if "__typename" in query: result={"__typename":"Query"}
                    else: result={"configuration":{"general":{"apiKey":"test-secret","stashes":[{"path":str(root)}],"ffmpegPath":str(decoder),"ffprobePath":str(probe)},"plugins":{}}}
                    out=json.dumps({"data":result}).encode()
                    self.send_response(200);self.send_header("Content-Length",str(len(out)));self.end_headers();self.wfile.write(out)
            server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            conn={"Host":"127.0.0.1","Port":server.server_port,"Dir":str(config)}
            def op(**args):
                proc=subprocess.run([sys.executable,str(PLUGIN)],input=json.dumps({"args":args,"server_connection":conn}),capture_output=True,text=True,timeout=8)
                return json.loads(proc.stdout)
            def wait(predicate):
                until=time.monotonic()+12
                while time.monotonic()<until:
                    result=predicate()
                    if result:return result
                    time.sleep(.05)
                self.fail("timed out: "+str(p.background_status(str(directory))))
            try:
                result=op(action="start_background",scan_action="full",index_mode="none")
                self.assertTrue(result["output"]["background"])
                wait(lambda:(base/"decoding").exists())
                self.assertTrue(p.background_status(str(directory))["active"])
                duplicate=op(action="start_background",scan_action="full",index_mode="none")
                self.assertIn("Another integrity task",duplicate["error"])
                self.assertEqual(op(action="pause_background")["output"]["requested"],"pause_background")
                wait(lambda:p.background_status(str(directory)).get("phase")=="paused")
                snapshot=p.scan_progress_results(str(directory))["scans"]["full"]
                self.assertTrue(snapshot["can_continue"])
                self.assertEqual(snapshot["checked"],1)
                self.assertFalse((directory/"full-all-files.csv").exists())
                self.assertNotIn("test-secret",(directory/"background.json").read_text()+(directory/"background.log").read_text())
                (base/"released").touch()
                self.assertTrue(op(action="start_background",scan_action="continue_full")["output"]["background"])
                wait(lambda:p.background_status(str(directory)).get("phase")=="finished")
                after=p.scan_progress_results(str(directory))["scans"]["full"]
                self.assertEqual(after["run"],snapshot["run"])
                self.assertEqual(after["checked"],3)
                self.assertTrue(after["complete"])
            finally:
                if p.background_status(str(directory)).get("active"):
                    op(action="stop_background")
                    wait(lambda:not p.background_status(str(directory)).get("active"))
                server.shutdown();server.server_close();thread.join()
