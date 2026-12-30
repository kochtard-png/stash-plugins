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
                assert self.headers["Cookie"]=="session=test"
                data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                query=data["query"]; v=data["variables"]
                if "configuration" in query:
                    result={"configuration":{"general":{"stashes":[{"path":str(owner.vid)},{"path":str(owner.pic)}],
                        "ffmpegPath":FFMPEG,"ffprobePath":FFPROBE},"plugins":{"mediaIntegrity":owner.settings}}}
                elif "findScenes" in query or "findImages" in query:
                    kind,key,objs=("findScenes","scenes",owner.scenes) if "findScenes" in query else ("findImages","images",owner.images)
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
                self.send_response(200);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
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
