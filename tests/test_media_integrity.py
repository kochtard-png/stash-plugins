"""Integration-style tests using a local mock Stash API and real FFmpeg."""
import csv
import http.server
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import sqlite3
import unittest
import zipfile

PLUGIN = pathlib.Path(__file__).resolve().parents[1] / "plugins/mediaIntegrity/mediaIntegrity.py"
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg and FFprobe required")
class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self.tmp.name)
        self.vid = self.base/"vids"; self.vid.mkdir()
        self.pic = self.base/"pics (test)"; self.pic.mkdir()
        self.outside = self.base/"pics (test)-backup"; self.outside.mkdir()
        (self.outside/"unrelated.png").write_bytes(b"not media")
        self.config = self.base/"config"; self.config.mkdir()
        subprocess.run([FFMPEG,"-hide_banner","-loglevel","error","-f","lavfi","-i","testsrc2=size=128x96:rate=10",
                        "-t","1","-c:v","mpeg4",str(self.vid/"good.mp4")],check=True)
        subprocess.run([FFMPEG,"-hide_banner","-loglevel","error","-f","lavfi","-i","color=red:s=64x64",
                        "-frames:v","1","-threads","1",str(self.pic/"good.png")],check=True)
        (self.vid/"broken.mp4").write_bytes((self.vid/"good.mp4").read_bytes()[:100])
        (self.pic/"broken.png").write_bytes((self.pic/"good.png").read_bytes()[:40])
        (self.pic/"empty.jpg").touch()
        (self.pic/"note.txt").write_text("hello")
        shutil.copyfile(self.pic/"good.png",self.pic/"unindexed.png")
        with zipfile.ZipFile(self.pic/"gallery.zip","w") as z:
            z.writestr("image.png",(self.pic/"good.png").read_bytes())
        (self.vid/"symlink.mp4").symlink_to(self.vid/"good.mp4")
        self.originals={p:p.read_bytes() for root in [self.vid,self.pic] for p in root.iterdir() if not p.is_symlink()}
        self.user_tag={"id":"1","name":"Personal tag"}
        self.tags=[self.user_tag.copy()]
        self.settings={}
        self.api_key=""
        self.key_rejected=False
        self.cookie_expired=False
        self.auth_requests=[]
        self.observe_overlap=False
        self.overlap_seen=False
        self.fail_index=False
        self.block_index=None
        def file_obj(p): return {"path":str(p),"zip_file":None}
        self.scenes=[{"id":"1","files":[file_obj(self.vid/"good.mp4")],"tags":[self.user_tag.copy()]},
                     {"id":"2","files":[file_obj(self.vid/"broken.mp4")],"tags":[self.user_tag.copy()]},
                     {"id":"3","files":[file_obj(self.vid/"missing.mp4")],"tags":[]},
                     {"id":"4","files":[file_obj(self.outside/"other.mp4")],"tags":[]}]
        self.images=[{"id":"1","visual_files":[file_obj(self.pic/"good.png")],"tags":[]},
                     {"id":"2","visual_files":[file_obj(self.pic/"broken.png")],"tags":[]},
                     {"id":"3","visual_files":[file_obj(self.pic/"empty.jpg")],"tags":[]},
                     {"id":"4","visual_files":[{"path":str(self.pic/"gallery.zip"/"image.png"),"zip_file":{"path":str(self.pic/"gallery.zip")}}],"tags":[]},
                     {"id":"5","visual_files":[file_obj(self.outside/"unrelated.png")],"tags":[]}]
        owner=self
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,*_): pass
            def do_POST(self):
                assert self.path=="/graphql"
                key=self.headers.get("ApiKey")
                cookie=self.headers.get("Cookie")
                if key:
                    assert cookie is None,"key requests must not carry the session"
                    authorized=key==owner.api_key and not owner.key_rejected
                    auth="key"
                else:
                    authorized=cookie=="session=test" and not owner.cookie_expired
                    auth="session"
                if not authorized:
                    self.send_error(401);return
                data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                query=data["query"]; v=data["variables"]
                owner.auth_requests.append((auth,query))
                if "__typename" in query:
                    assert auth=="key"
                    owner.cookie_expired=True
                    result={"__typename":"Query"}
                elif "configuration" in query:
                    result={"configuration":{"general":{"stashes":[{"path":str(owner.vid)},{"path":str(owner.pic)}],
                        "ffmpegPath":FFMPEG,"ffprobePath":FFPROBE,"apiKey":owner.api_key},"plugins":{"mediaIntegrity":owner.settings}}}
                elif "findScenes" in query or "findImages" in query:
                    kind,key,objs=("findScenes","scenes",owner.scenes) if "findScenes" in query else ("findImages","images",owner.images)
                    if owner.observe_overlap and key=="scenes":
                        # Hold first GraphQL response until at least one physical
                        # check commits. A serial implementation cannot pass.
                        until=time.monotonic()+5
                        while time.monotonic()<until:
                            with sqlite3.connect(owner.config/"media-integrity"/"integrity.sqlite3") as db:
                                runs=db.execute("SELECT checked+reused FROM runs WHERE mode='quick'").fetchone()
                            if runs and runs[0]>0:
                                owner.overlap_seen=True
                                break
                            time.sleep(.02)
                    if owner.block_index is not None and key=="scenes":
                        owner.block_index.wait(timeout=10)
                    if owner.fail_index and key=="images":
                        body=json.dumps({"errors":[{"message":"simulated index failure"}]}).encode()
                        self.send_response(200);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(body)));self.end_headers()
                        self.wfile.write(body)
                        return
                    criterion=v["scope"]["path"]
                    assert criterion["modifier"]=="MATCHES_REGEX"
                    assert ("scene_filter:$scope" if key=="scenes" else "image_filter:$scope") in query
                    files_key = "files" if key=="scenes" else "visual_files"
                    objs=[obj for obj in objs if any(re.search(criterion["value"], f["path"]) for f in obj[files_key])]
                    page=v["filter"]["page"];per=v["filter"]["per_page"]
                    result={kind:{"count":len(objs),key:objs[(page-1)*per:page*per]}}
                elif "findTags" in query:
                    result={"findTags":{"tags":[t for t in owner.tags if t["name"]==v["name"]]}}
                elif "tagCreate" in query:
                    t={"id":str(len(owner.tags)+1),"name":v["input"]["name"]}
                    owner.tags.append(t);result={"tagCreate":t}
                elif "bulkSceneUpdate" in query or "bulkImageUpdate" in query:
                    key,objs=("bulkSceneUpdate",owner.scenes) if "bulkSceneUpdate" in query else ("bulkImageUpdate",owner.images)
                    inp=v["input"]; tagids=inp["tag_ids"]["ids"]; updated=[]
                    for obj in objs:
                        if obj["id"] not in inp["ids"]: continue
                        if inp["tag_ids"]["mode"]=="ADD":
                            obj["tags"]+=[t for t in owner.tags if t["id"] in tagids and t not in obj["tags"]]
                        else:
                            obj["tags"]=[t for t in obj["tags"] if t["id"] not in tagids]
                        updated.append({"id":obj["id"]})
                    result={key:updated}
                else:
                    raise AssertionError(query)
                body=json.dumps({"data":result}).encode()
                self.send_response(200);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(body)));self.end_headers()
                try:self.wfile.write(body)
                except (BrokenPipeError,ConnectionResetError):pass
        self.server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();self.tmp.cleanup()

    def run_plugin(self,action,**args):
        payload={"server_connection":{"Scheme":"http","Host":"127.0.0.1","Port":self.server.server_port,
                   "Dir":str(self.config),"SessionCookie":{"Name":"session","Value":"test"}},"args":{"action":action,**args}}
        p=subprocess.run([sys.executable,str(PLUGIN)],input=json.dumps(payload),capture_output=True,text=True,timeout=60)
        self.assertEqual(p.returncode,0,p.stderr)
        out=json.loads(p.stdout)
        self.assertNotIn("error",out,p.stderr)
        return out["output"],p.stderr

    def csv(self,name):
        with (self.config/"media-integrity"/name).open() as f:
            return list(csv.DictReader(f))

    def test_parallel_overlap_failure_and_sequential(self):
        self.observe_overlap=True
        output,logs=self.run_plugin("quick")
        self.assertTrue(self.overlap_seen,"physical checks never overlapped the index request")
        self.assertTrue(output["index_complete"])
        self.assertEqual(output["files"],9)
        self.assertIn("Reconciling inventory: 1 additional indexed paths",logs)
        progress,_=self.run_plugin("progress")
        state=progress["scans"]["quick"]
        self.assertEqual(state["index_progress"]["phase"],"done")
        self.assertEqual(state["index_progress"]["processed"],7)
        self.assertEqual(state["checked"]+state["reused"],9)
        self.assertEqual(sum(v["found"] for v in state["file_types"].values()),9)
        self.assertEqual(sum(v["processed"] for v in state["file_types"].values()),9)
        self.observe_overlap=False
        self.fail_index=True
        output,logs=self.run_plugin("quick")
        self.assertFalse(output["index_complete"])
        self.assertEqual(output["files"],9)
        review,_=self.run_plugin("review",mode="quick",filter="unindexed")
        self.assertIsNone(review["scan"]["unindexed_media"])
        progress,_=self.run_plugin("progress")
        self.assertEqual(progress["scans"]["quick"]["index_progress"]["phase"],"failed")
        self.fail_index=False
        self.settings["sequentialIndex"]=True
        output,logs=self.run_plugin("quick")
        self.assertTrue(output["index_complete"])
        self.assertNotIn("running in parallel",logs)
        self.assertEqual(output["files"],9)

    def test_index_api_key_survives_expired_cookie_and_is_not_persisted(self):
        # First run creates a partial index using the session. Then resume
        # through the real entrypoint with a configured key and fresh cookie.
        self.fail_index=True
        first,_=self.run_plugin("quick")
        self.assertFalse(first["index_complete"])
        self.fail_index=False
        self.api_key="mock-secret-key-not-for-logs"
        self.auth_requests.clear()
        result,logs=self.run_plugin("resume_index_quick")
        self.assertTrue(result["index_complete"])
        self.assertIn("Stash index authentication: configured API key",logs)
        self.assertTrue(self.cookie_expired)
        calls=[auth for auth,query in self.auth_requests if "findScenes" in query or "findImages" in query]
        self.assertTrue(calls)
        self.assertEqual(set(calls),{"key"})
        self.assertNotIn(self.api_key,logs+json.dumps(result))
        for path in (self.config/"media-integrity").iterdir():
            if path.is_file(): self.assertNotIn(self.api_key.encode(),path.read_bytes())
        # Fresh media scan uses a separate child spawned with the key; the
        # initial session expires during the header-only validation probe.
        self.cookie_expired=False
        self.auth_requests.clear()
        result,logs=self.run_plugin("quick")
        self.assertTrue(result["index_complete"])
        self.assertTrue(self.cookie_expired)
        calls=[auth for auth,query in self.auth_requests if "findScenes" in query or "findImages" in query]
        self.assertTrue(calls)
        self.assertEqual(set(calls),{"key"})
        self.assertNotIn(self.api_key,logs+json.dumps(result))

    def test_rejected_api_key_falls_back_to_session(self):
        self.api_key="mock-rejected-secret"
        self.key_rejected=True
        result,logs=self.run_plugin("quick")
        self.assertTrue(result["index_complete"])
        self.assertIn("API key unavailable or rejected; using existing session",logs)
        self.assertNotIn(self.api_key,logs+json.dumps(result))
        calls=[auth for auth,query in self.auth_requests if "findScenes" in query or "findImages" in query]
        self.assertTrue(calls)
        self.assertEqual(set(calls),{"session"})

    def test_interrupt_parallel_and_resume(self):
        self.block_index=threading.Event()
        payload={"server_connection":{"Scheme":"http","Host":"127.0.0.1","Port":self.server.server_port,
                   "Dir":str(self.config),"SessionCookie":{"Name":"session","Value":"test"}},"args":{"action":"quick"}}
        proc=subprocess.Popen([sys.executable,str(PLUGIN)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            proc.stdin.write(json.dumps(payload));proc.stdin.close();proc.stdin=None
            end=time.monotonic()+10
            state=None
            while time.monotonic()<end:
                try:
                    with sqlite3.connect(self.config/"media-integrity"/"integrity.sqlite3") as db:
                        row=db.execute("SELECT state FROM scan_progress WHERE mode='quick'").fetchone()
                        state=json.loads(row[0]) if row else None
                    if state and state["phase"]=="waiting_index":break
                except sqlite3.OperationalError:pass
                time.sleep(.05)
            self.assertIsNotNone(state)
            self.assertEqual(state["phase"],"waiting_index")
            self.assertEqual(state["checked"],8)
            proc.terminate()
            out,err=proc.communicate(timeout=10)
            self.assertIn("Scan stopped",json.loads(out)["error"])
        finally:
            self.block_index.set()
            self.block_index=None
            if proc.poll() is None: proc.kill();proc.communicate()
        progress,_=self.run_plugin("progress")
        self.assertEqual(progress["scans"]["quick"]["phase"],"interrupted")
        self.assertFalse(progress["scans"]["quick"]["active"])
        output,logs=self.run_plugin("resume_quick_index")
        self.assertTrue(output["index_complete"])
        self.assertEqual(output["files"],9)
        self.assertIn("Reusing filesystem inventory",logs)
        progress,_=self.run_plugin("progress")
        self.assertEqual(progress["scans"]["quick"]["reused"],8)
        self.assertEqual(progress["scans"]["quick"]["checked"],1)

    def test_decode_detects_truncation_after_valid_header(self):
        intact=self.vid/"faststart.mp4"
        subprocess.run([FFMPEG,"-hide_banner","-loglevel","error","-f","lavfi","-i",
                        "testsrc2=size=160x120:rate=20","-t","4","-c:v","mpeg4",
                        "-movflags","+faststart",str(intact)],check=True)
        bad=self.vid/"tail-cut.mp4"
        data=intact.read_bytes();bad.write_bytes(data[:len(data)*2//3])
        output,_=self.run_plugin("full")
        rows={os.path.basename(r["path"]):r["status"] for r in self.csv("full-all-files.csv")}
        self.assertEqual(rows["faststart.mp4"],"DECODE_OK")
        self.assertEqual(rows["tail-cut.mp4"],"DECODE_REVIEW")

    def test_priority_worker_with_index_reconciliation(self):
        self.images.append({"id":"6","visual_files":[{"path":str(self.pic/"missing.zip"/"x.jpg"),
            "zip_file":{"path":str(self.pic/"missing.zip")}}],"tags":[]})
        result,logs=self.run_plugin("full",gpu_mode="cpu",archive_worker=True)
        self.assertTrue(result["complete"])
        self.assertTrue(result["index_complete"])
        self.assertEqual(result["files"],10)
        self.assertEqual(result["results"]["MISSING"],2)
        self.assertEqual(result["results"]["ARCHIVE_CRC_OK"],1)
        self.assertIn("Reconciling inventory: 2 additional indexed paths",logs)
        progress,_=self.run_plugin("progress")
        state=progress["scans"]["full"]
        self.assertEqual(state["checked"],10)
        self.assertEqual(state["decoder_counts"]["archive_crc"],1)
        self.assertEqual(state["video_workers"],["cpu"])
        self.assertIsNone(state["archive_active"])
        rows=self.csv("full-all-files.csv")
        self.assertEqual(len({row["path"] for row in rows}),10)
        self.run_plugin("full",gpu_mode="cpu",archive_worker=True)
        progress,_=self.run_plugin("progress")
        self.assertEqual(progress["scans"]["full"]["reused"],8)
        self.assertEqual(progress["scans"]["full"]["checked"],2)
        self.run_plugin("quick",archive_worker=True)
        progress,_=self.run_plugin("progress")
        self.assertFalse(progress["scans"]["quick"]["archive_worker"])

    def test_full_quick_resume_retry_tags(self):
        output,logs=self.run_plugin("full")
        self.assertTrue(output["complete"])
        self.assertIn("Stash index: 3 scene entries matching scan roots",logs)
        self.assertIn("Stash index: 4 image entries matching scan roots",logs)
        self.assertEqual(output["files"],9)
        self.assertEqual(output["flagged"],4)
        self.assertEqual(output["results"]["DECODE_OK"],3)
        self.assertEqual(output["results"]["PROBE_REVIEW"],2)
        self.assertEqual(output["results"]["ZERO_BYTES"],1)
        self.assertEqual(output["results"]["MISSING"],1)
        self.assertEqual(output["results"]["ARCHIVE_CRC_OK"],1)
        self.assertEqual(output["unindexed_media"],1)
        review,_=self.run_plugin("review",mode="full")
        self.assertEqual(review["matching"],4)
        self.assertTrue(review["scan"]["complete"])
        self.assertEqual(review["scan"]["counts"]["DECODE_OK"],3)
        self.assertTrue(any(r["links"]==[{"kind":"scene","id":"3"}] for r in review["rows"]))
        unindexed,_=self.run_plugin("review",mode="full",filter="unindexed")
        self.assertEqual(unindexed["matching"],1)
        self.assertIn("unindexed.png",unindexed["rows"][0]["path"])
        search,_=self.run_plugin("review",mode="full",filter="all",search="BROKEN")
        self.assertEqual(search["matching"],2)
        self.assertIn("unindexed.png",self.csv("full-unindexed-media.csv")[0]["path"])
        self.assertEqual(len(self.tags),1) # no tags by default
        resumed,logs=self.run_plugin("full")
        self.assertIn("resumed 8",logs) # missing always rechecked
        self.assertEqual(resumed["flagged"],4)
        quick,_=self.run_plugin("quick")
        self.assertEqual(quick["flagged"],2) # readable truncations not diagnosed in quick mode
        self.assertEqual(len(self.csv("full-needs-review.csv")),4)
        self.run_plugin("tags")
        self.assertEqual({t["name"] for t in self.scenes[1]["tags"]},{"Personal tag","Media Integrity: Suspected Corrupt"})
        self.assertEqual({t["name"] for t in self.scenes[2]["tags"]},{"Media Integrity: Missing File"})
        self.assertEqual({t["name"] for t in self.scenes[0]["tags"]},{"Personal tag"})
        self.assertFalse(self.scenes[3]["tags"])
        self.assertFalse(self.images[4]["tags"])
        # Only intentional test repair changes bytes; the plugin itself must not.
        for p,original in self.originals.items():
            self.assertEqual(p.read_bytes(),original)
        shutil.copyfile(self.vid/"good.mp4",self.vid/"broken.mp4")
        retry,_=self.run_plugin("retry")
        self.assertEqual(retry["flagged"],3)
        self.run_plugin("tags")
        self.assertEqual({t["name"] for t in self.scenes[1]["tags"]},{"Personal tag"})
        self.assertEqual(len(self.csv("full-needs-review.csv")),3)
        exported,_=self.run_plugin("export")
        self.assertEqual(len(exported["reports"]),2)

if __name__=="__main__":
    unittest.main()
