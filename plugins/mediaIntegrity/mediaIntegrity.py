#!/usr/bin/env python3
"""Stash external plugin entry point. No third-party Python packages required."""
import base64
import collections
import csv
import ctypes
import datetime as dt
import fcntl
import fnmatch
import hashlib
import http.client
import json
import math
import os
import ntpath
import re
import selectors
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import time
import tempfile
import urllib.request
import urllib.error
import zipfile
from pathlib import Path

PLUGIN = "mediaIntegrity"
VERSION = "1"  # Bump if the validation criteria or result semantics change.
BLOCK = 4 * 1024 * 1024
VIDEOS = set("mkv mp4 m4v mov avi wmv asf mpg mpeg m2v m2ts mts ts vob webm flv divx 3gp 3g2 ogv rm rmvb f4v mxf av1 h264 h265 hevc 264 265 nut dv".split())
IMAGES = set("jpg jpeg jpe jfif png apng gif webp bmp dib tif tiff heic heif hif avif jxl jp2 j2k jpf jpx ico pcx tga ppm pgm pbm pnm pam dng cr2 cr3 nef arw raf orf rw2 sr2 pef raw psd xcf svg svgz exr hdr".split())
AUDIO = set("mp3 m4a aac flac ogg opus wav wma aiff aif alac ac3 eac3 dts mka ape".split())
ARCHIVES = {"zip", "cbz"}
GPU_OK = {"DECODE_OK_VAAPI", "DECODE_OK_CUDA", "DECODE_OK_QSV"}
TORRENT_STATUSES = {"TORRENT_EMPTY", "TORRENT_PARTIAL"}
GOOD = {"DECODE_OK", "ARCHIVE_CRC_OK", "READ_OK_UNVERIFIED", "IGNORED_MARKER"} | GPU_OK | TORRENT_STATUSES
INDEX_MODES = {"full","archive","scenes","none"}
# The original four values remain compatible with older queued/native tasks.
VIDEO_MODES = {"cpu":("cpu",),"intel":("intel",),"nvidia":("nvidia",),"both":("intel","nvidia"),
               "cpu_intel":("cpu","intel"),"cpu_nvidia":("cpu","nvidia"),"all":("cpu","intel","nvidia")}
DEFAULT_MARKERS = ".nogallery;.nomedia;.DS_Store;Thumbs.db"
FLAG = {"ZERO_BYTES", "UNREADABLE", "PROBE_REVIEW", "DECODE_REVIEW", "UNSUPPORTED_MEDIA",
        "DECODE_TIMEOUT", "CHANGED", "STAT_ERROR", "MISSING", "ARCHIVE_REVIEW"}
# Only these exact tag names are managed by this plugin.
TAG_NAMES = {
    "passed": "Media Integrity: Passed",
    "review": "Media Integrity: Review Required",
    "corrupt": "Media Integrity: Suspected Corrupt",
    "empty": "Media Integrity: Empty File",
    "unreadable": "Media Integrity: Unreadable",
    "missing": "Media Integrity: Missing File",
}
SEVERITY = {"passed": 0, "review": 1, "corrupt": 2, "empty": 3, "unreadable": 4, "missing": 5}
STATUS_TAG = {
    "DECODE_OK": "passed", "ARCHIVE_CRC_OK": "review",
    "READ_OK_UNVERIFIED": "review", "PROBE_REVIEW": "corrupt",
    "DECODE_REVIEW": "corrupt", "ARCHIVE_REVIEW": "corrupt",
    "ZERO_BYTES": "empty", "UNREADABLE": "unreadable", "STAT_ERROR": "unreadable",
    "MISSING": "missing", "UNSUPPORTED_MEDIA": "review", "DECODE_TIMEOUT": "review", "CHANGED": "review",
}

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

def clean(value, limit=1500):
    return " ".join(str(value).split()).encode("utf-8", "backslashreplace").decode("utf-8")[:limit]

def log(message, level="i"):
    print("\x01" + level + "\x02" + clean(message), file=sys.stderr, flush=True)

def progress(value):
    print("\x01p\x02" + str(round(max(0, min(1, value)), 5)), file=sys.stderr, flush=True)

def display_path(path):
    return os.fsdecode(path).encode("utf-8", "backslashreplace").decode("utf-8")

def classify(path):
    ext = os.path.splitext(os.fsdecode(path))[1].lower().lstrip(".")
    for kind, extensions in (("video", VIDEOS), ("image", IMAGES), ("audio", AUDIO), ("archive", ARCHIVES)):
        if ext in extensions:
            return kind
    return "other"

def signature(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

def inside(path, root):
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False

def normalize_roots(values, state_dir):
    roots = []
    for value in values:
        if not isinstance(value, str) or not os.path.isabs(value):
            raise ValueError("Scan roots must be absolute container-local paths")
        path = os.path.normpath(value)
        if not os.path.isdir(path):
            raise ValueError("Scan root missing or inaccessible: " + display_path(path))
        real = os.path.realpath(path)
        if real == "/" or inside(os.path.realpath(state_dir), real) or inside(real, os.path.realpath(state_dir)):
            raise ValueError("A scan root cannot include the configuration/state directory or filesystem root")
        if not any(inside(path, r) for r in roots):
            roots = [r for r in roots if not inside(r, path)]
            roots.append(path)
    if not roots:
        raise ValueError("No scan roots configured. Set Scan roots in the plugin settings.")
    return sorted(roots)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class StashConnectionError(RuntimeError):
    def __init__(self,message,retryable=False):
        super().__init__(message)
        self.retryable=retryable


class Stash:
    def __init__(self, connection):
        self.connection=dict(connection)
        scheme = connection.get("Scheme", "http")
        host = connection.get("Host") or "127.0.0.1"
        port = int(connection.get("Port", 9999))
        if scheme not in ("http","https") or not (1 <= port <= 65535) or any(c in host for c in "/@?#"):
            raise ValueError("Invalid Stash callback connection")
        if ":" in host and not host.startswith("["):
            host = "[" + host + "]"
        self.url = f"{scheme}://{host}:{port}/graphql"
        self.headers = {"Content-Type":"application/json", "Accept":"application/json"}
        key=connection.get("ApiKey")
        cookie = connection.get("SessionCookie") or {}
        if isinstance(key,str) and key:
            self.headers["ApiKey"]=key
        elif cookie.get("Name") and cookie.get("Value"):
            self.headers["Cookie"] = cookie["Name"]+"="+cookie["Value"]
        # Do not send session credentials through proxy environment variables or redirects.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def gql(self, query, variables=None):
        payload = json.dumps({"query":query, "variables":variables or {}}).encode()
        req = urllib.request.Request(self.url, data=payload, headers=self.headers)
        try:
            with self.opener.open(req, timeout=120) as response:
                result = json.load(response)
        except urllib.error.HTTPError as e:
            code=e.code
            e.close()
            raise StashConnectionError(f"Stash API HTTP {code}",code in (408,425,429,500,502,503,504)) from None
        except (OSError, http.client.HTTPException) as e:
            raise StashConnectionError("Stash API connection failed: "+type(e).__name__,True) from None
        except ValueError:
            raise StashConnectionError("Stash API returned invalid JSON",True) from None
        if result.get("errors"):
            # Never log a full response or session credentials.
            raise RuntimeError("Stash GraphQL error: " + clean(result["errors"][0].get("message","unknown")))
        if not isinstance(result.get("data"), dict):
            raise RuntimeError("Stash API returned no data")
        return result["data"]

    def index_client(self):
        """Discover Stash's configured key using the current authorized session.
        Scope the key to the index client; never put it in reports or settings.
        """
        try:
            key=self.gql("query { configuration { general { apiKey } } }")["configuration"]["general"].get("apiKey")
            if not isinstance(key,str) or not key.strip():
                log("Stash index authentication: existing session (no configured API key)")
                return self
            connection={**self.connection,"ApiKey":key}
            connection.pop("SessionCookie",None)
            client=Stash(connection)
            # Verify the header alone works before abandoning the valid cookie.
            client.gql("query { __typename }")
        except (RuntimeError,OSError,ValueError,KeyError,TypeError,AttributeError):
            # Errors from the credential lookup/probe must never expose the key.
            log("Stash index API key unavailable or rejected; using existing session","w")
            return self
        log("Stash index authentication: configured API key")
        return client

    def config(self):
        data = self.gql("query { configuration { general { stashes { path } ffmpegPath ffprobePath } plugins(include:[\"mediaIntegrity\"]) } }")
        config = data["configuration"]
        return config["general"], (config.get("plugins") or {}).get(PLUGIN, {}) or {}

    def object_page(self, kind, roots, page, include_tags=True):
        # Stash v0.32 supports path MATCHES_REGEX on both scene and image filters.
        # Match an absolute directory boundary, not just a substring; escape
        # regex metacharacters (Go regexp accepts the standard escaped syntax).
        metacharacters = set(r"\.^$|?*+()[]{}")
        escaped = ["".join("\\" + c if c in metacharacters else c for c in root.rstrip("/")) for root in roots]
        pattern = "^(" + "|".join(escaped) + ")/"
        scope = {"value": pattern, "modifier": "MATCHES_REGEX"}
        if kind == "scene":
            query = """query($filter:FindFilterType!,$scope:SceneFilterType!){findScenes(filter:$filter,scene_filter:$scope){count scenes{id files{path zip_file{path}} tags{id name}}}}"""
            key, items = "findScenes", "scenes"
        elif kind=="file":
            # Fetch physical file records directly, not millions of gallery image
            # objects. Stash 0.32 FileFilterType.zip_file supports IS_NULL.
            query="""query($filter:FindFilterType!,$scope:FileFilterType!){findFiles(filter:$filter,file_filter:$scope){count files{id path zip_file{id}}}}"""
            key,items="findFiles","files"
        else:
            query = """query($filter:FindFilterType!,$scope:ImageFilterType!){findImages(filter:$filter,image_filter:$scope){count images{id visual_files{... on ImageFile{path zip_file{path}} ... on VideoFile{path zip_file{path}}} tags{id name}}}}"""
            key, items = "findImages", "images"
        if not include_tags: query=query.replace(" tags{id name}","")
        file_scope={"path":scope}
        if kind=="file": file_scope["zip_file"]={"modifier":"IS_NULL"}
        data=self.gql(query, {"filter":{"page":page,"per_page":500,"sort":"id","direction":"ASC"},
                              "scope":file_scope})[key]
        return data["count"],data[items]

    def objects(self,kind,roots,on_count=None,include_tags=True):
        page=1
        while True:
            count,batch=self.object_page(kind,roots,page,include_tags)
            if page==1:
                if on_count: on_count(count)
                log(f"Stash index: {count:,} {kind} entries matching scan roots")
            yield from batch
            if not batch or page*500>=count: break
            page+=1

    def find_tag(self, name, create=True):
        data = self.gql("""query($name:String!){findTags(tag_filter:{name:{value:$name,modifier:EQUALS}},filter:{per_page:100}){tags{id name}}}""", {"name":name})
        exact = [str(t["id"]) for t in data["findTags"]["tags"] if t["name"] == name]
        if len(exact) > 1:
            raise RuntimeError("Duplicate exact plugin tag: "+name)
        if exact:
            return exact[0]
        if not create:
            return None
        result = self.gql("""mutation($input:TagCreateInput!){tagCreate(input:$input){id name}}""",
                          {"input":{"name":name,"ignore_auto_tag":True,"description":"Managed by Media Integrity Checker; review results before taking action."}})
        return str(result["tagCreate"]["id"])

    def bulk_tags(self, kind, ids, tag_ids, mode):
        if not ids or not tag_ids:
            return
        if kind == "scene":
            query = "mutation($input:BulkSceneUpdateInput!){bulkSceneUpdate(input:$input){id}}"
        else:
            query = "mutation($input:BulkImageUpdateInput!){bulkImageUpdate(input:$input){id}}"
        self.gql(query, {"input":{"ids":ids,"tag_ids":{"ids":tag_ids,"mode":mode}}})

def binary(setting, fallback):
    candidate = (shutil.which(setting) if setting and not os.path.isabs(setting) else setting) or shutil.which(fallback)
    if not candidate or not os.path.isfile(candidate) or not os.access(candidate, os.X_OK):
        raise ValueError("Missing executable: " + fallback)
    return candidate

# Stash raw tasks may be stopped via SIGKILL; ensure the decoder receives a
# parent-death signal on Linux. A scan is single-threaded, so preexec_fn is safe here.
LIBC = ctypes.CDLL(None) if sys.platform.startswith("linux") else None
def child_guard():
    parent = os.getppid()
    LIBC.prctl(1, signal.SIGKILL, 0, 0, 0)
    if os.getppid() != parent or parent == 1:
        os._exit(125)

def command(args, timeout=None):
    return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout, check=False, preexec_fn=child_guard if LIBC else None)

def errtext(result):
    return clean(result.stderr.decode("utf-8","replace")) or f"Exit code {result.returncode}"

def unsupported(detail):
    return any(x in detail.lower() for x in ("decoder not found","no decoder","unsupported codec",
        "not yet implemented","not currently supported","unknown decoder","not supported",
        "function not implemented","unsupported format","decoder (codec"))

def marker_patterns(value=None):
    value=DEFAULT_MARKERS if value is None else value
    if not isinstance(value,str) or len(value)>4096:
        raise ValueError("Invalid marker patterns")
    return tuple(p.strip() for p in value.replace("\n",";").split(";") if p.strip())


def torrent_placeholder(path,kind,size):
    # qBittorrent uses a final .!qB suffix; do not confuse other similar names.
    if kind=="other" and os.fsdecode(path).lower().endswith(".!qb"):
        return "TORRENT_EMPTY" if size==0 else "TORRENT_PARTIAL"
    return None

TORRENT_DETAILS = {
    "TORRENT_EMPTY":"Zero-byte qBittorrent placeholder; inferred from .!qB suffix, not content-validated",
    "TORRENT_PARTIAL":"Readable qBittorrent partial-download filename; inferred from .!qB suffix, completeness not verified",
}

def ignored_marker(path, kind, size, patterns):
    # Only empty non-media regular files, never a missing/unreadable or empty media file.
    return kind=="other" and size==0 and not torrent_placeholder(path,kind,size) and any(fnmatch.fnmatchcase(os.path.basename(os.fsdecode(path)),p) for p in patterns)


def gpu_input(gpu, devices):
    if gpu=="intel" and devices.get("intel_backend")=="qsv":
        return ["-init_hw_device",f"qsv=integrity:hw,child_device={devices[gpu]}",
                "-hwaccel","qsv","-hwaccel_device","integrity","-hwaccel_output_format","qsv"]
    method="vaapi" if gpu=="intel" else "cuda"
    return ["-hwaccel",method,"-hwaccel_device",devices[gpu],"-hwaccel_output_format",method]


def hardware_diagnostics(stderr):
    # libva prints informational driver initialisation even at FFmpeg error level.
    # Retain every non-informational line; never suppress decoder errors.
    return b"\n".join(line for line in stderr.splitlines() if not line.strip().startswith(b"libva info:")).strip()

def gpu_available(ffmpeg, gpu, device, intel_backend="vaapi"):
    method="qsv" if gpu=="intel" and intel_backend=="qsv" else "vaapi" if gpu=="intel" else "cuda"
    spec=f"qsv=integrity:hw,child_device={device}" if method=="qsv" else f"{method}=integrity:{device}"
    try:
        r=command([ffmpeg,"-nostdin","-hide_banner","-loglevel","error",
            "-init_hw_device",spec,"-f","lavfi","-i","color=s=64x64",
            "-frames:v","1","-f","null","-"],30)
        return (r.returncode==0 and not hardware_diagnostics(r.stderr),errtext(r))
    except (OSError,subprocess.TimeoutExpired) as exc:
        return False,clean(exc)


# Throughput is logical file-work credit, not physical I/O. Full media and
# archive checks credit half to the read and half to decode/CRC. Retries
# cannot earn the same bytes twice; complete files count once even if flagged.
def add_sample(samples,clock,value):
    if samples and clock<samples[-1][0]:
        return
    if len(samples)>1 and int(clock)==int(samples[-1][0]):
        samples[-1]=[clock,value]
    else:
        samples.append([clock,value])
    while len(samples)>2 and samples[1][0]<clock-31:
        del samples[0]

def recent_rate(samples,end,value,start):
    if end<=start:
        return None
    cutoff=max(start,end-30)
    prior=[start,0]
    for t,v in [*samples,[end,value]]:
        if t>=cutoff:
            baseline=prior[1]+(v-prior[1])*(cutoff-prior[0])/max(t-prior[0],1e-9) if t>prior[0] else v
            return max(0,(value-baseline)/(end-cutoff)) if end>cutoff else None
        prior=[t,v]
    return 0

def throughput_snapshot(state,end):
    stats=state.get("worker_stats")
    if stats is None or not state.get("check_started"):
        return
    live={**state.get("gpu_active",{})}
    for slot in ("cpu","cpu_video","archive"):
        if state.get(slot+"_active"):
            live[slot]=state[slot+"_active"]
    elapsed=state.get("media_elapsed",0)
    start=state["check_started"]
    by_worker={}
    for slot in dict.fromkeys([*stats,*live]):
        data=stats.get(slot,{})
        job=live.get(slot)
        completed=data.get("bytes",0)
        samples=[*data.get("samples",[])]
        partial=0
        current=None
        if job and state["active"]:
            partial=job.get("work_bytes",0)
            add_sample(samples,job["started"],completed)
            for t,v in job.get("work_samples",[]):
                add_sample(samples,t,completed+v)
            current=partial/max(end-job["started"],.001)
            if job.get("stage_samples") and job.get("stage_started") is not None and job.get("done") is not None:
                job["recent_speed"]=recent_rate(job["stage_samples"],end,job["done"],job["stage_started"])
        credit=completed+partial
        by_worker[slot]=dict(files=data.get("files",0),bytes=completed,work_bytes=credit,
            current_bps=current,recent_bps=recent_rate(samples,end,credit,start) if state["active"] else None,
            average_bps=credit/elapsed if elapsed>0 else None)
    state["throughput_workers"]=by_worker
    state["throughput"]={k:sum(v[k] or 0 for v in by_worker.values()) if by_worker else 0
        for k in ("current_bps","recent_bps","average_bps","work_bytes")}
    if elapsed<=0: state["throughput"]["average_bps"]=None
    if not state["active"]:
        state["throughput"]["recent_bps"]=None
        state["throughput"]["current_bps"]=None

# Small atomic snapshots live beside the database; workers never write SQLite.
# The run/assignment identifier prevents a previous file's progress appearing
# under the next file. Small files avoid writes until they take noticeable time.
class WorkerProgress:
    def __init__(self,directory,mode,run,slot,token,size=0,kind="other"):
        self.path=Path(directory)/(mode+"-worker-"+slot+".json")
        self.state={"run":run,"token":token}
        self.last=0
        self.created=time.monotonic()
        self.size=size
        self.two_pass=mode=="full" and kind!="other"
        self.state.update(work_bytes=0,work_samples=[],stage_samples=[])

    def __call__(self,stage,done=None,total=None,unit=None,method=None,reason=None,speed=None):
        clock=time.monotonic()
        changed=self.state.get("stage")!=stage or (done==0 and (self.state.get("done") or 0)>0)
        if changed:
            self.state.update(stage=stage,stage_started=time.time(),done=None,total=None,unit=None,method=None,speed=None,stage_samples=[])
        # Keep the original hardware failure visible throughout CPU fallback.
        self.state.update(done=done,total=total,unit=unit,method=method,speed=speed)
        if reason: self.state["reason"]=clean(reason,500)
        wall=time.time()
        fraction=max(0,min(1,done/total)) if done is not None and total and total>0 else 0
        credit=self.size*(fraction*(.5 if self.two_pass else 1) if stage=="reading" else .5+.5*fraction if self.two_pass else 0)
        self.state["work_bytes"]=max(self.state["work_bytes"],int(credit))
        if done is not None:
            add_sample(self.state["stage_samples"],wall,done)
        add_sample(self.state["work_samples"],wall,self.state["work_bytes"])
        if clock-self.created<1 and not reason: return
        if not changed and clock-self.last<1 and not reason: return
        self.last=clock
        self.state["updated"]=time.time()
        tmp=self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self.state,ensure_ascii=True),encoding="utf-8")
            os.replace(tmp,self.path)
        except OSError:
            # Losing progress must never turn valid media into corrupt media.
            pass

def worker_progress_snapshot(directory,mode,run,slot,assignment):
    if not assignment.get("token"): return assignment
    try:
        with open(Path(directory)/(mode+"-worker-"+slot+".json"),"rb") as f:
            state=json.loads(f.read(16384))
        if state.get("run")==run and state.get("token")==assignment["token"]:
            return {**assignment,**state}
    except (OSError,ValueError,TypeError,AttributeError):
        pass
    return assignment

# FFmpeg 7.1 NVDEC chooses the native hardware surface format, not the
# source planar format. Request exactly one valid format for hwdownload.
NVDEC_DOWNLOAD={
    "yuv420p":"nv12","yuvj420p":"nv12","nv12":"nv12",
    "yuv420p10le":"p010le","p010le":"p010le",
    "yuv420p12le":"p016le","p016le":"p016le",
    "yuv444p":"yuv444p","yuvj444p":"yuv444p",
    "yuv444p10le":"yuv444p16le","yuv444p12le":"yuv444p16le","yuv444p16le":"yuv444p16le",
}

def decode_command(args,timeout,report=None,media_duration=None):
    """Drain both FFmpeg pipes, preserving errors and reporting timestamp progress.
    Bound retained stderr/progress state and enforce the existing per-attempt timeout."""
    start=time.monotonic()
    maximum={"frame":0,"out_time_us":0}
    stderr=bytearray()
    overflow=False
    buffer=b""
    speed=None
    with subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          preexec_fn=child_guard if LIBC else None) as proc:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout,selectors.EVENT_READ,"stdout")
                selector.register(proc.stderr,selectors.EVENT_READ,"stderr")
                def parse(line):
                    nonlocal speed
                    key,sep,value=line.decode("utf-8","replace").partition("=")
                    value=value.strip()
                    if not sep: return
                    if key in maximum and value.lstrip("-").isdigit():
                        maximum[key]=max(maximum[key],int(value))
                    elif key=="speed":
                        try:
                            v=float(value.rstrip("x"))
                            speed=v if math.isfinite(v) and v>0 else None
                        except ValueError: speed=None
                    elif key=="progress" and report:
                        report(maximum["out_time_us"]/1e6,media_duration,speed)
                while selector.get_map() or proc.poll() is None:
                    if timeout and time.monotonic()-start>=timeout:
                        raise subprocess.TimeoutExpired(args,timeout)
                    if not selector.get_map():
                        proc.wait(timeout=max(0,timeout-(time.monotonic()-start)) if timeout else None)
                        break
                    for key,_ in selector.select(.25):
                        data=os.read(key.fileobj.fileno(),65536)
                        if not data:
                            selector.unregister(key.fileobj)
                            if key.data=="stdout" and buffer:
                                parse(buffer);buffer=b""
                            continue
                        if key.data=="stderr":
                            if len(stderr)+len(data)>8192: overflow=True
                            if len(stderr)<8192: stderr.extend(data[:8192-len(stderr)])
                            # Do not overlook a diagnostic following excessive whitespace.
                            if data.strip() and not stderr.strip():
                                stderr[:]=data.strip()[:8192]
                        else:
                            lines=(buffer+data).split(b"\n")
                            buffer=lines.pop()[-16384:]
                            for line in lines: parse(line)
            if overflow: stderr[-32:]=b"\n[diagnostics truncated]\n"
            return proc.wait(),bytes(stderr),maximum
        except BaseException:
            if proc.poll() is None: proc.kill()
            proc.wait()
            raise

def media_check(path, kind, ffprobe, ffmpeg, threads, timeout, gpu=None, devices=None, reporter=None):
    if reporter: reporter("probing")
    # Keep probing and decoding local. No URL inputs or network protocols.
    try:
        probe = command([ffprobe,"-v","error","-protocol_whitelist","file,pipe",
            "-show_entries","stream=index,codec_type,codec_name,pix_fmt:stream_disposition=attached_pic:format=duration",
            "-of","json",path], 120)
    except subprocess.TimeoutExpired:
        return "PROBE_REVIEW","FFprobe timed out"
    if probe.returncode or probe.stderr.strip():
        detail = errtext(probe)
        specialised = kind == "image" and os.path.splitext(path)[1].lower().lstrip(".") in {
            "heic","heif","hif","avif","jxl","dng","cr2","cr3","nef","arw","raf","orf","rw2","sr2","pef","raw","psd","xcf","svg","svgz"}
        return ("UNSUPPORTED_MEDIA" if unsupported(detail) or specialised else "PROBE_REVIEW"), detail
    try:
        info = json.loads(probe.stdout)
        streams = info["streams"]
    except (ValueError, KeyError, TypeError):
        return "PROBE_REVIEW","Invalid FFprobe response"
    expected = "audio" if kind == "audio" else "video"
    if not any(s.get("codec_type")==expected and not s.get("disposition",{}).get("attached_pic",0) for s in streams):
        return "PROBE_REVIEW","Expected media stream not found"
    if any(s.get("codec_type") in ("video","audio") and s.get("codec_name") in (None,"unknown") for s in streams):
        return "UNSUPPORTED_MEDIA","Unknown video/audio codec"
    # Check every audio/video stream. Multiple video streams or attached pictures
    # use software because a single hardware-download filter cannot certify all streams.
    videos=[v for v in streams if v.get("codec_type")=="video"]
    eligible=kind=="video" and len(videos)==1 and not videos[0].get("disposition",{}).get("attached_pic",0)
    try:
        media_duration=float(info.get("format",{}).get("duration",0))
        if not math.isfinite(media_duration) or media_duration<=0: media_duration=None
    except (TypeError,ValueError): media_duration=None
    def decode(accel=None,fallback=None,resident=False,retry_reason=None):
        stage="hardware" if accel else "fallback" if fallback else "software"
        method=("qsv" if accel=="intel" and devices.get("intel_backend")=="qsv" else accel) or "cpu"
        if reporter: reporter(stage,done=0,total=media_duration,unit="seconds",method=method,reason=fallback or retry_reason)
        hw=gpu_input(accel,devices) if accel else []
        # Exact native format avoids expensive auto-negotiation. The opt-in
        # resident path forces hardware pixel format and disables auto conversion.
        if accel and resident:
            fmt="qsv" if method=="qsv" else "vaapi" if accel=="intel" else "cuda"
            filters=["-c:v","wrapped_avframe","-pix_fmt","+"+fmt]
        elif accel:
            pixel=videos[0].get("pix_fmt")
            native=NVDEC_DOWNLOAD.get(pixel)
            if native is None:
                return "UNSUPPORTED_MEDIA","No known "+("NVDEC" if accel=="nvidia" else "Intel")+" download format for "+str(pixel)
            filters=["-vf","hwdownload,format="+native]
        else:
            filters=[]
        def update(decoded,total,speed):
            if reporter: reporter(stage,done=decoded,total=total,unit="seconds",method=method,speed=speed)
        try:
            code,errors,maximum=decode_command([ffmpeg,"-nostdin","-hide_banner","-loglevel","error","-xerror",
                "-err_detect","explode","-protocol_whitelist","file,pipe","-threads",str(threads),
                *hw,"-i",path,"-map","0:v?","-map","0:a?","-sn","-dn",*filters,"-filter_threads","1",
                "-filter_complex_threads","1","-max_error_rate","0","-nostats",
                "-progress","pipe:1","-f","null","-"],timeout or None,update,media_duration)
        except subprocess.TimeoutExpired:
            return "DECODE_TIMEOUT","Decode exceeded configured time limit"
        errors=hardware_diagnostics(errors) if accel else errors
        if code or errors.strip():
            detail=clean(errors.decode("utf-8","replace")) or f"Exit code {code}"
            return ("UNSUPPORTED_MEDIA" if unsupported(detail) else "DECODE_REVIEW"),detail
        def max_metric(key):
            return maximum.get(key,0)
        if expected=="video" and max_metric("frame")<=0:
            return "DECODE_REVIEW","No decoded video/image frames"
        if expected=="audio" and max_metric("out_time_us")<=0:
            return "DECODE_REVIEW","No decoded audio duration"
        try:
            duration=float(info.get("format",{}).get("duration",0))
            decoded=max_metric("out_time_us")/1e6
            if kind in ("video","audio") and math.isfinite(duration) and duration>0 and decoded>0 and duration-decoded>max(5,duration*0.02):
                return "DECODE_REVIEW",f"Decoded timestamp {decoded:.1f}s is shorter than reported duration {duration:.1f}s; verify timing/truncation"
        except (TypeError,ValueError):
            pass
        return "DECODE_OK","All bytes read; FFmpeg decoded available video/audio/image streams"
    if gpu and eligible:
        resident=bool(devices.get("resident"))
        status,detail=decode(gpu,resident=resident)
        resident_error=None
        if resident and status!="DECODE_OK":
            resident_error=detail
            status,detail=decode(gpu,retry_reason="GPU-resident attempt failed: "+clean(resident_error,300))
            resident=False
        if status=="DECODE_OK":
            qsv=gpu=="intel" and devices.get("intel_backend")=="qsv"
            name="Intel QSV" if qsv else "Intel VAAPI" if gpu=="intel" else "NVIDIA CUDA/NVDEC"
            code="DECODE_OK_QSV" if qsv else "DECODE_OK_VAAPI" if gpu=="intel" else "DECODE_OK_CUDA"
            return code,detail+" using "+name+" for video; not software-equivalent"+(" | GPU-resident frames" if resident else " | Explicit frame download")+((" | Resident retry: "+clean(resident_error,500)) if resident_error else "")
        # GPU/driver/codec errors are not proof of damaged media.
        cpu_status,cpu_detail=decode(fallback=detail)
        return cpu_status,cpu_detail+" | Software fallback from "+gpu+": "+clean(detail,500)
    if gpu and not eligible:
        reason="Multiple video streams or attached pictures require software decoding"
        status,detail=decode(fallback=reason)
        return status,detail+" | Software fallback from "+gpu+": "+reason
    return decode()

def inspect(path, st, kind, mode, ffprobe, ffmpeg, threads, timeout, gpu=None, devices=None, patterns=None, reporter=None):
    torrent=torrent_placeholder(path,kind,st.st_size)
    if st.st_size == 0:
        if torrent: return torrent,TORRENT_DETAILS[torrent]
        if ignored_marker(path,kind,st.st_size,marker_patterns() if patterns is None else patterns):
            return "IGNORED_MARKER","Expected empty non-media marker; not content-validated"
        return "ZERO_BYTES","Empty regular file"
    total = 0
    if reporter: reporter("reading",done=0,total=st.st_size,unit="bytes")
    try:
        flags = os.O_RDONLY | getattr(os,"O_NOFOLLOW",0) | getattr(os,"O_NONBLOCK",0)
        with os.fdopen(os.open(path,flags),"rb") as f:
            actual = os.fstat(f.fileno())
            if not stat.S_ISREG(actual.st_mode) or signature(actual)!=signature(st):
                return "CHANGED","File changed before opening"
            while True:
                data = f.read(BLOCK)
                if not data:
                    break
                total += len(data)
                if reporter: reporter("reading",done=total,total=st.st_size,unit="bytes")
        if total != st.st_size:
            return "CHANGED","Read length differs from initial size"
    except OSError as exc:
        return "UNREADABLE",clean(exc)
    if torrent: return torrent,TORRENT_DETAILS[torrent]
    if mode=="quick" or kind=="other":
        return "READ_OK_UNVERIFIED","All bytes read; content not decoded"
    if kind=="archive":
        # Validate ZIP data CRC without extraction. Limit decompression size.
        try:
            with zipfile.ZipFile(path) as archive:
                entries = archive.infolist()
                if len(entries)>100000 or sum(e.file_size for e in entries)>10*1024**3:
                    return "UNSUPPORTED_MEDIA","Archive exceeds CRC validation safety limit"
                if any(e.flag_bits & 1 for e in entries):
                    return "UNSUPPORTED_MEDIA","Encrypted archive"
                expanded=sum(e.file_size for e in entries)
                validated=0
                if reporter: reporter("archive",done=0,total=expanded,unit="bytes")
                for entry in entries:
                    with archive.open(entry) as member:
                        while True:
                            data=member.read(BLOCK)
                            if not data: break
                            validated+=len(data)
                            if reporter: reporter("archive",done=validated,total=expanded,unit="bytes")
                return "ARCHIVE_CRC_OK","Archive CRC verified; individual image content not decoded"
        except (NotImplementedError,RuntimeError) as exc:
            return "UNSUPPORTED_MEDIA",clean(exc)
        except Exception as exc:
            return "ARCHIVE_REVIEW",clean(exc)
    try:
        return media_check(path,kind,ffprobe,ffmpeg,threads,timeout,gpu,devices,reporter)
    except OSError as exc:
        raise RuntimeError("Failed to launch media decoder: "+clean(exc)) from None

def run_index_mode(db,mode,run):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_progress'").fetchone():
        row=db.execute("SELECT state FROM scan_progress WHERE mode=? AND run=?",(mode,run)).fetchone()
        if row: return json.loads(row[0]).get("index_mode","full")
    return "full"


def index_absence_known(scope,complete,kind):
    return bool(complete and (scope in ("full","archive")))


class Store:
    def __init__(self, directory, inherited_lock=None):
        os.makedirs(directory, mode=0o700, exist_ok=True)
        self.directory = directory
        self.lock = os.fdopen(inherited_lock,"a") if inherited_lock is not None else open(os.path.join(directory,"scan.lock"),"a")
        try:
            fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.close()
            raise RuntimeError("Another integrity task is running") from None
        self.db = sqlite3.connect(os.path.join(directory,"integrity.sqlite3"))
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS records(
            mode TEXT,path BLOB,stamp TEXT,size INTEGER,kind TEXT,status TEXT,detail TEXT,checked TEXT,seen TEXT,
            PRIMARY KEY(mode,path));
        CREATE INDEX IF NOT EXISTS records_seen ON records(mode,seen);
        CREATE TABLE IF NOT EXISTS runs(
            mode TEXT PRIMARY KEY,run TEXT,roots TEXT,started TEXT,completed INTEGER,walk_errors INTEGER,index_complete INTEGER,
            skipped INTEGER,checked INTEGER,reused INTEGER);
        CREATE TABLE IF NOT EXISTS inventory(path BLOB PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS links(mode TEXT,run TEXT,path BLOB,kind TEXT,object_id TEXT,PRIMARY KEY(mode,run,path,kind,object_id));
        CREATE TABLE IF NOT EXISTS walk_errors(path TEXT,error TEXT);
        CREATE TABLE IF NOT EXISTS scan_progress(mode TEXT PRIMARY KEY,run TEXT NOT NULL,state TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS index_progress(mode TEXT PRIMARY KEY,run TEXT NOT NULL,state TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS inventory_parts(mode TEXT,path BLOB,source INTEGER,PRIMARY KEY(mode,source,path));
        CREATE TABLE IF NOT EXISTS index_cache_scope(mode TEXT PRIMARY KEY,scope TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS inventory_cache(mode TEXT PRIMARY KEY,roots TEXT NOT NULL,
            physical_at TEXT,index_at TEXT,skipped INTEGER NOT NULL DEFAULT 0,legacy INTEGER NOT NULL DEFAULT 0);
        """)
        self.db.commit()

    def close(self):
        self.db.close(); self.lock.close()

    def run_id(self,mode):
        row = self.db.execute("SELECT run FROM runs WHERE mode=?",(mode,)).fetchone()
        return row[0] if row else None

    def put(self,mode,path,st,status,detail,run,commit=True):
        stamp = json.dumps([VERSION,*signature(st)]) if st else ""
        self.db.execute("INSERT OR REPLACE INTO records VALUES(?,?,?,?,?,?,?,?,?)",
            (mode,path,stamp,st.st_size if st else 0,classify(path),status,clean(detail),now(),run))
        if commit: self.db.commit()

    def mark_reused(self,mode,path,run,commit=True):
        self.db.execute("UPDATE records SET seen=? WHERE mode=? AND path=?",(run,mode,path))
        if commit: self.db.commit()

    def errors(self,path,error):
        self.db.execute("INSERT INTO walk_errors VALUES(?,?)",(display_path(path),clean(error)))

    def export(self,mode):
        state = self.db.execute("SELECT * FROM runs WHERE mode=?",(mode,)).fetchone()
        if not state:
            return None
        _,run,roots,started,complete,errors,index_complete,skipped,checked,reused = state
        scope=run_index_mode(self.db,mode,run)
        # seen=run selects only current scan records; an interrupted scan is explicitly partial.
        prefix = os.path.join(self.directory,mode)
        header = ["path","size_bytes","kind","status","detail","checked_utc","indexed_in_stash"]
        counts = collections.Counter()
        unindexed = 0
        total = 0
        with open(prefix+"-all-files.csv.tmp","w",encoding="utf-8",newline="") as allf, open(prefix+"-needs-review.csv.tmp","w",encoding="utf-8",newline="") as badf, open(prefix+"-unindexed-media.csv.tmp","w",encoding="utf-8",newline="") as unindexedf:
            a,b,u = csv.writer(allf),csv.writer(badf),csv.writer(unindexedf)
            a.writerow(header); b.writerow(header); u.writerow(header)
            query = """SELECT r.path,r.size,r.kind,r.status,r.detail,r.checked,
                       EXISTS(SELECT 1 FROM links l WHERE l.mode=r.mode AND l.run=r.seen AND l.path=r.path)
                       FROM records r WHERE r.mode=? AND r.seen=? ORDER BY r.path"""
            for path,size,kind,status,detail,checked_utc,indexed in self.db.execute(query,(mode,run)):
                index_label = "yes" if indexed else "no" if index_absence_known(scope,index_complete,kind) else "unknown"
                row = [display_path(path),size,kind,status,detail,checked_utc,index_label]
                a.writerow(row)
                if status in FLAG: b.writerow(row)
                if index_label=="no" and kind in ("image","video"):
                    u.writerow(row); unindexed+=1
                counts[status]+=1;total+=size or 0
        lines = ["MEDIA INTEGRITY CHECKER",f"Started: {started}",f"Exported: {now()}",
            f"Mode: {mode}",f"Scan complete: {'yes' if complete else 'no'}",f"Filesystem walk errors: {errors}",
            f"Stash index scope: {scope}",f"Stash index cross-check complete: {'yes' if index_complete else 'no'}",f"Roots: {roots}",
            f"Files recorded: {sum(counts.values()):,}",f"Recorded size: {total/1e9:.3f} GB",
            f"Symlinks / nonregular skipped: {skipped}",f"Newly checked: {checked}; reused: {reused}",
            f"Files needing review: {sum(counts[s] for s in FLAG):,}",f"Unindexed media (selected scope): {unindexed:,}" if index_complete and scope in ("full","archive") else "Unindexed media: unknown (index skipped, limited or incomplete)","",
            *[f"{k}: {v:,}" for k,v in sorted(counts.items())],"",
            "Decoder errors are candidates for review, not conclusive proof of damage.",
            "Hardware-decoded passes are not equivalent to strict software verification. Empty ignored markers are not content-validated.",
            "Unsupported or unrecognised content may be only byte-read. ZIP CRC does not validate member images.",
            "Subtitles, metadata, RAW and multipart images are not fully content-validated.",
            "No checksum baseline: silent changes can remain undetected.",
            "An interrupted run includes only files checked/reused so far; resume to finish."]
        progress_row=self.db.execute("SELECT state FROM scan_progress WHERE mode=? AND run=?",(mode,run)).fetchone()
        if progress_row:
            snapshot=json.loads(progress_row[0])
            if snapshot.get("inventory_reused") or snapshot.get("index_reused"):
                lines[9:9]=["Inventory reused: "+str(bool(snapshot.get("inventory_reused"))),
                            "Stash index reused: "+str(bool(snapshot.get("index_reused"))),
                            "Filesystem inventory timestamp: "+str(snapshot.get("inventory_at") or "unknown"),
                            "Stash index timestamp: "+str(snapshot.get("index_at") or "unknown"),
                            "Coverage is limited to the selected snapshot; new files or changed Stash links may be absent."]
        with open(prefix+"-summary.txt.tmp","w",encoding="utf-8") as f:
            f.write("\n".join(lines)+"\n")
        for suffix in ("-all-files.csv","-needs-review.csv","-unindexed-media.csv","-summary.txt"):
            os.replace(prefix+suffix+".tmp",prefix+suffix)
        log(f"{mode}: {sum(counts.values()):,} recorded; {sum(counts[s] for s in FLAG):,} need review; reports {prefix}-*")
        return {"mode":mode,"complete":bool(complete),"files":sum(counts.values()),
                "flagged":sum(counts[s] for s in FLAG),"unindexed_media":unindexed if index_complete and scope in ("full","archive") else None,"index_complete":bool(index_complete),"index_mode":scope,"reports":self.directory,"results":dict(counts)}

def paths_of(obj,kind):
    if kind=="file":
        if obj.get("zip_file"):
            raise RuntimeError("Physical-file filter returned an archive member; index coverage incomplete")
        return [os.path.normpath(obj["path"])] if obj.get("path") else []
    files = obj.get("files" if kind=="scene" else "visual_files") or []
    return list(dict.fromkeys(os.path.normpath((f.get("zip_file") or {}).get("path") or f["path"])
                             for f in files if f.get("path")))

FILE_KINDS=("video","archive","image","audio","other")

def adaptive_kind(file_types,available):
    """Lowest completed fraction among assignable non-archive types."""
    # Stable ties favour video, then images, audio, and other files.
    candidates=[kind for kind in FILE_KINDS if kind!="archive" and kind in available]
    return min(candidates,key=lambda kind: file_types[kind]["processed"]/max(1,file_types[kind]["found"]),default=None)


def empty_file_types():
    return {kind:dict(found=0,processed=0,checked=0,reused=0) for kind in FILE_KINDS}

def path_kind_counts(db,query,params=()):
    """Group a saved path set once, never on the live progress polling route."""
    db.create_function("integrity_kind",1,classify,deterministic=True)
    return dict(db.execute("SELECT integrity_kind(path),COUNT(*) FROM ("+query+") GROUP BY 1",params))

def merge_index_inventory(db,mode,telemetry):
    counts=path_kind_counts(db,"SELECT path FROM inventory_parts p WHERE mode=? AND source=1 AND NOT EXISTS(SELECT 1 FROM inventory i WHERE i.path=p.path)",(mode,))
    db.execute("INSERT OR IGNORE INTO inventory SELECT path FROM inventory_parts WHERE mode=? AND source=1",(mode,))
    for kind,count in counts.items(): telemetry.state["file_types"][kind]["found"]+=count

def saved_file_types(db,mode,run,state,include_index=None):
    """Reconstruct an older checkpoint or index-only plan without media I/O.
    Older records don't distinguish new checks from reused results per type."""
    rows=empty_file_types()
    for kind,count in db.execute("SELECT kind,COUNT(*) FROM records WHERE mode=? AND seen=? GROUP BY kind",(mode,run)):
        if kind in rows: rows[kind]["processed"]=count
    old=state.get("file_types")
    for kind,value in rows.items():
        prior=(old or {}).get(kind,{})
        if prior.get("processed")==value["processed"]:
            value["checked"]=prior.get("checked")
            value["reused"]=prior.get("reused")
        else:
            value["checked"]=value["reused"]=None
    if include_index is None:
        include_index=state.get("total") is not None and (not state.get("parallel_index") or state.get("reconciling"))
        if state.get("index_mode")=="none": include_index=False
    cache=db.execute("SELECT roots,legacy FROM inventory_cache WHERE mode=?",(mode,)).fetchone()
    current=db.execute("SELECT roots FROM runs WHERE mode=? AND run=?",(mode,run)).fetchone()
    if not cache or not current or json.loads(cache[0])!=json.loads(current[0]):
        for value in rows.values(): value["found"]=None
        return rows
    # The union retains recorded paths from the current run even if an index-only
    # refresh removed an association. Count each physical path once.
    query="SELECT path FROM inventory_parts WHERE mode=?"+("" if include_index or cache[1] else " AND source=0")+" UNION SELECT path FROM records WHERE mode=? AND seen=?"
    counts=path_kind_counts(db,query,(mode,mode,run))
    for kind,value in rows.items(): value["found"]=counts.get(kind,0)
    return rows

def file_type_breakdown(directory,args):
    """Explicit, read-only legacy snapshot query (never run every 10 seconds)."""
    mode,run=args.get("mode"),args.get("run")
    if mode not in ("full","quick") or not isinstance(run,str) or len(run)>100:
        raise ValueError("Invalid scan selection")
    db=sqlite3.connect((Path(directory)/"integrity.sqlite3").resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
    try:
        db.execute("PRAGMA query_only=ON");db.execute("BEGIN")
        current=db.execute("SELECT run FROM runs WHERE mode=?",(mode,)).fetchone()
        if not current or current[0]!=run: raise ValueError("Scan changed; refresh progress")
        snapshot=db.execute("SELECT state FROM scan_progress WHERE mode=? AND run=?",(mode,run)).fetchone()
        state=json.loads(snapshot[0]) if snapshot else {}
        rows=state.get("file_types") or saved_file_types(db,mode,run,state)
        return {"run":run,"file_types":rows,"calculated_at":now(),"total_known":state.get("total") is not None}
    finally: db.close()


class ScanProgress:
    """Small persistent progress snapshot; no additional media reads."""
    def __init__(self, db, mode, run):
        self.db, self.mode, self.run = db, mode, run
        self.state = dict(phase="inventory", discovered=0, total=None, current=None,
                          current_size=None, current_started=None, checked=0, reused=0, flagged=0,
                          checked_bytes=0, reused_bytes=0, index_entries=0,
                          index_kind=None, check_started=None, check_elapsed=0,
                          started=time.time(), finished=None,file_types=empty_file_types())
        self.check_clock=None

    def update(self, **values):
        self.state.update(values)
        self.state["updated"]=time.time()
        self.db.execute("INSERT OR REPLACE INTO scan_progress VALUES(?,?,?)",
                        (self.mode,self.run,json.dumps(self.state,ensure_ascii=True)))

    def begin_checks(self,total):
        self.check_clock=time.monotonic()
        self.update(phase="checking",total=total,discovered=total,current=None,
                    current_size=None,check_started=time.time(),check_elapsed_at=time.time(),index_kind=None)

    def checked(self,checked,reused,flagged,checked_bytes,reused_bytes):
        self.update(checked=checked,reused=reused,flagged=flagged,
                    checked_bytes=checked_bytes,reused_bytes=reused_bytes,
                    check_elapsed=max(0,time.monotonic()-self.check_clock),check_elapsed_at=time.time(),
                    current=None,current_size=None,current_started=None,cpu_active=None)


def scan_lock_held(directory,mode,lock_type="progress"):
    """A kernel lock, not a stale PID or heartbeat, proves the scan owns its lock."""
    try:
        with open(os.path.join(directory,mode+"-"+lock_type+".lock"),"rb") as f:
            try:
                fcntl.flock(f,fcntl.LOCK_SH|fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            return False
    except FileNotFoundError:
        return False


def scan_progress_results(directory):
    """Poll both scan modes using a bounded O(1) checkpoint query."""
    path=Path(directory)/"integrity.sqlite3"
    result={"scans":{},"server_time":time.time(),"background":background_status(directory)}
    if not path.is_file():
        return result
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_progress'").fetchone()
        index_exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='index_progress'").fetchone()
        for mode,run,started,complete,checked,reused in db.execute(
                "SELECT mode,run,started,completed,checked,reused FROM runs"):
            row=db.execute("SELECT state FROM scan_progress WHERE mode=? AND run=?",(mode,run)).fetchone() if exists else None
            if not row:
                # Old checkpoints keep all review data but lack detailed telemetry.
                result["scans"][mode]=dict(run=run,phase="legacy",complete=bool(complete),
                                            active=None,checked=checked,reused=reused,started=started)
                continue
            state=json.loads(row[0])
            active=scan_lock_held(directory,mode) and state["phase"] not in ("done","incomplete","interrupted","paused")
            if not active and state["phase"] not in ("done","incomplete","interrupted","paused"):
                state["last_phase"]=state["phase"]
                state["phase"]="interrupted"
            state.update(run=run,active=active,complete=bool(complete))
            latest=db.execute("SELECT mode FROM runs ORDER BY CAST(run AS INTEGER) DESC LIMIT 1").fetchone()
            cache=db.execute("SELECT physical_at,legacy FROM inventory_cache WHERE mode=?",(mode,)).fetchone() if db.execute("SELECT 1 FROM sqlite_master WHERE name='inventory_cache'").fetchone() else None
            state["can_continue"]=bool(not active and not complete and state.get("action") in {"full","quick","retry","fresh",*RESUME_ACTIONS} and latest and latest[0]==mode and cache and cache[0] and not cache[1] and state.get("check_started") and state.get("total") is not None and state.get("file_types"))
            end=result["server_time"] if active else (state.get("finished") or state["updated"])
            state["elapsed"]=max(0,end-state["started"]-state.get("paused_total",0))
            processed=state["checked"]+state["reused"]
            remaining=None if state["total"] is None else max(0,state["total"]-processed)
            state["remaining"]=remaining
            state["media_elapsed"]=state.get("check_elapsed",0)
            if active and state["phase"]=="checking":
                anchor=state.get("check_elapsed_at") or (state.get("check_started") if not state.get("reconciling") and not state.get("check_elapsed") else state.get("current_started"))
                if anchor: state["media_elapsed"]+=max(0,end-anchor)
                state["gpu_active"]={gpu:worker_progress_snapshot(directory,mode,run,gpu,job)
                    for gpu,job in state.get("gpu_active",{}).items() if gpu in ("intel","nvidia")}
                if state.get("archive_active"):
                    state["archive_active"]=worker_progress_snapshot(directory,mode,run,"archive",state["archive_active"])
                if state.get("cpu_video_active"):
                    state["cpu_video_active"]=worker_progress_snapshot(directory,mode,run,"cpu_video",state["cpu_video_active"])
                if state.get("cpu_active"):
                    state["cpu_active"]=worker_progress_snapshot(directory,mode,run,"cpu",state["cpu_active"])
            throughput_snapshot(state,end)
            state["eta_seconds"]=None
            if active and state["phase"]=="checking" and remaining is not None and processed>=10 and state["check_elapsed"]>=30:
                # File-count estimate; reused results and varying file sizes can skew it.
                state["eta_seconds"]=round(remaining*state["media_elapsed"]/processed)
            if active and state["phase"]=="checking":
                jobs=[*state.get("gpu_active",{}).values(),*[state[k] for k in ("cpu_active","cpu_video_active","archive_active") if state.get(k)]]
                estimates=[]
                final_stages=0
                for job in jobs:
                    rate=job.get("recent_speed")
                    if rate is None:
                        rate=job.get("speed") if job.get("unit")=="seconds" else None
                    if rate and rate>0 and job.get("total") is not None and job.get("done") is not None:
                        estimates.append(max(0,job["total"]-job["done"])/rate)
                        if job.get("stage") in ("hardware","software","fallback","archive") or (job.get("stage")=="reading" and (mode=="quick" or job.get("kind")=="other")):
                            final_stages+=1
                if jobs and remaining is not None and remaining<=len(jobs):
                    # Tail of the scan: every remaining file is already assigned.
                    # Never predict completion from file count when one is stalled
                    # or still in its initial readability pass.
                    state["eta_seconds"]=round(max(estimates)) if final_stages==len(jobs) else None
                elif estimates:
                    state["eta_seconds"]=max(state["eta_seconds"] or 0,round(max(estimates)))
            if index_exists:
                idx=db.execute("SELECT state FROM index_progress WHERE mode=? AND run=?",(mode,run)).fetchone()
                if idx:
                    index=json.loads(idx[0])
                    index_active=scan_lock_held(directory,mode,"index")
                    if index["phase"]=="running" and not (index_active or (active and not state.get("parallel_index"))):
                        index["phase"]="interrupted"
                    end=result["server_time"] if index["phase"]=="running" else index.get("finished") or index["updated"]
                    index["elapsed"]=max(0,end-index["started"])
                    index["processed"]=sum(index["counts"].values())
                    total=index["totals"].get(index["kind"])
                    done=index["counts"].get(index["kind"],0)
                    duration=max(0,end-index.get("kind_started",end))
                    session_done=done-index.get("kind_start_count",0)
                    index["kind_total"]=total
                    planned=index.get("kinds",["scene","image"])
                    index["total"]=sum(index["totals"][k] for k in planned) if all(k in index["totals"] for k in planned) else None
                    index["eta_seconds"]=round(max(0,total-done)*duration/session_done) if index["phase"]=="running" and total is not None and session_done>=100 and duration>=30 else None
                    index["active"]=index_active or (active and index["phase"]=="running")
                    state["index_progress"]=index
            result["scans"][mode]=state
        return result
    finally:
        db.close()


RESUME_ACTIONS = {
    "resume_full":("full",True,True), "resume_quick":("quick",True,True),
    "resume_full_index":("full",True,False), "resume_quick_index":("quick",True,False),
    "resume_full_files":("full",False,True), "resume_quick_files":("quick",False,True),
}


def prepare_resume(store,roots,mode,skip_files,skip_index,index_mode="full"):
    """Validate cached phases before replacing any previous scan/result state."""
    db=store.db
    row=db.execute("SELECT roots,physical_at,index_at,skipped,legacy FROM inventory_cache WHERE mode=?",(mode,)).fetchone()
    if row is None and skip_files and skip_index:
        # v0.1.4 stored a single merged inventory. Import only when the latest
        # run demonstrably finished both discovery phases and owns that inventory.
        last=db.execute("SELECT mode,run,roots,walk_errors,index_complete,skipped FROM runs ORDER BY CAST(run AS INTEGER) DESC LIMIT 1").fetchone()
        if last and last[0]==mode and json.loads(last[2])==roots and last[3]==0 and last[4]:
            progress_row=db.execute("SELECT state FROM scan_progress WHERE mode=? AND run=?",(mode,last[1])).fetchone()
            if progress_row:
                state=json.loads(progress_row[0])
                count=db.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]
                if state.get("total") is not None and state["total"]==count and state.get("check_started") is not None:
                    stamp=dt.datetime.fromtimestamp(state["check_started"],dt.timezone.utc).isoformat(timespec="seconds")
                    db.execute("DELETE FROM inventory_parts WHERE mode=?",(mode,))
                    db.execute("INSERT INTO inventory_parts SELECT ?,path,0 FROM inventory",(mode,))
                    db.execute("INSERT INTO inventory_cache VALUES(?,?,?,?,?,1)",(mode,json.dumps(roots),stamp,stamp,last[5]))
                    db.commit()
                    row=(json.dumps(roots),stamp,stamp,last[5],1)
                    log("Imported completed v0.1.4 merged inventory; independent refresh requires a normal scan.")
    if row is None or json.loads(row[0])!=roots:
        raise ValueError("No reusable inventory for these exact roots and scan mode. Run the normal scan first.")
    if row[4] and not (skip_files and skip_index):
        raise ValueError("This older inventory combines filesystem and index paths. Run a normal scan once to enable independent refresh.")
    if skip_files and not row[1]:
        raise ValueError("Filesystem enumeration did not complete successfully. Use a task that refreshes files.")
    if skip_index and not row[2]:
        raise ValueError("Stash index cross-check did not complete successfully. Use a task that refreshes the index.")
    if skip_index:
        scope=db.execute("SELECT scope FROM index_cache_scope WHERE mode=?",(mode,)).fetchone()
        if (scope[0] if scope else "full")!=index_mode:
            raise ValueError("Saved Stash index uses a different cross-check mode. Choose reuse inventory, refresh Stash index.")
    return row


def inventory(store, roots, api, mode, run, telemetry, skip_files=False, skip_index=False, parallel=False,index_mode="full"):
    db=store.db
    db.execute("DELETE FROM inventory")
    db.execute("DELETE FROM walk_errors")
    # Rebuild only the requested phase, retaining a separate snapshot per mode.
    if not skip_files and not skip_index:
        db.execute("DELETE FROM inventory_parts WHERE mode=?",(mode,))
        db.execute("INSERT OR REPLACE INTO inventory_cache VALUES(?,?,NULL,NULL,0,0)",(mode,json.dumps(roots)))
    if not skip_files:
        db.execute("UPDATE inventory_cache SET physical_at=NULL,skipped=0 WHERE mode=?",(mode,))
        db.execute("DELETE FROM inventory_parts WHERE mode=? AND source=0",(mode,))
    if not skip_index:
        db.execute("UPDATE inventory_cache SET index_at=NULL WHERE mode=?",(mode,))
        db.execute("DELETE FROM inventory_parts WHERE mode=? AND source=1",(mode,))
        db.execute("DELETE FROM links WHERE mode=?",(mode,))
        db.execute("DELETE FROM index_cache_scope WHERE mode=?",(mode,))
    db.commit()
    skipped,errors=0,0
    if skip_files:
        cached=db.execute("SELECT physical_at,skipped FROM inventory_cache WHERE mode=?",(mode,)).fetchone()
        skipped=cached[1]
        counts=path_kind_counts(db,"SELECT path FROM inventory_parts WHERE mode=? AND source=0",(mode,))
        files=sum(counts.values())
        for kind,count in counts.items(): telemetry.state["file_types"][kind]["found"]=count
        telemetry.update(inventory_reused=True,inventory_at=cached[0],discovered=files,current=None)
        db.commit()
        log(f"Reusing filesystem inventory: {files:,} paths (snapshot {cached[0]})")
    else:
        files=0
        def error(e):
            store.errors(e.filename or "",e)
        for root in roots:
            log("Enumerating "+root)
            telemetry.update(current=display_path(root),discovered=files)
            db.commit()
            for directory,dirs,names in os.walk(root,followlinks=False,onerror=error):
                for name in list(dirs):
                    if os.path.islink(os.path.join(directory,name)):
                        dirs.remove(name);skipped+=1
                for name in names:
                    path=os.path.join(directory,name)
                    try:
                        st=os.lstat(path)
                        if not stat.S_ISREG(st.st_mode):
                            skipped+=1;continue
                    except OSError:
                        pass
                    cursor=db.execute("INSERT OR IGNORE INTO inventory_parts VALUES(?,?,0)",(mode,os.fsencode(path)))
                    files+=cursor.rowcount
                    if cursor.rowcount: telemetry.state["file_types"][classify(path)]["found"]+=1
                    if cursor.rowcount and files%5000==0:
                        telemetry.update(discovered=files,current=display_path(directory))
                        db.commit();log(f"Enumerated {files:,} files")
                if time.time()-telemetry.state["updated"]>=2:
                    telemetry.update(discovered=files,current=display_path(directory))
                db.commit()
        errors=db.execute("SELECT COUNT(*) FROM walk_errors").fetchone()[0]
        physical_at=now() if not errors else None
        db.execute("UPDATE inventory_cache SET physical_at=?,skipped=? WHERE mode=?",(physical_at,skipped,mode))
        telemetry.update(inventory_at=physical_at,discovered=files)
        db.commit()
    # Physical inventory is immutable while the independent index process runs.
    db.execute("INSERT OR IGNORE INTO inventory SELECT path FROM inventory_parts WHERE mode=? AND source=0",(mode,))
    db.commit()
    index_complete=False
    if index_mode=="none":
        log("Stash index cross-check skipped by request; physical files only")
        telemetry.update(index_at=None,current=None)
        db.commit()
    elif skip_index:
        index_at=db.execute("SELECT index_at FROM inventory_cache WHERE mode=?",(mode,)).fetchone()[0]
        telemetry.update(index_reused=True,index_at=index_at,current=None)
        db.execute("UPDATE runs SET index_complete=1 WHERE mode=? AND run=?",(mode,run))
        db.commit()
        index_complete=True
        log("Reusing Stash index cross-check (snapshot "+index_at+")")
    elif not parallel:
        telemetry.update(phase="index",current=None,discovered=files)
        db.commit()
        index_complete=index_phase(db,api,mode,run,roots,index_mode)
        index_at=db.execute("SELECT index_at FROM inventory_cache WHERE mode=?",(mode,)).fetchone()[0]
        telemetry.update(index_at=index_at)
        db.commit()
    if index_mode!="none" and (not parallel or skip_index):
        merge_index_inventory(db,mode,telemetry)
        telemetry.update(discovered=sum(v["found"] for v in telemetry.state["file_types"].values()))
        db.commit()
    return skipped,errors,index_complete


INDEX_CHECKPOINT_VERSION=1

def index_page_digest(batch):
    return hashlib.sha256(json.dumps(batch,sort_keys=True,ensure_ascii=True,separators=(",",":")).encode()).hexdigest()

def index_phase(db,api,mode,run,roots,index_mode="full",resume=False):
    """Commit each complete API page with its cursor and boundary digest."""
    kinds={"full":("scene","image"),"archive":("file",),"scenes":("scene",)}[index_mode]
    state=dict(phase="running",kind=kinds[0],counts={k:0 for k in kinds},totals={},kinds=list(kinds),
               scope=index_mode,unique_paths=0,archive_paths=0,started=time.time(),kind_started=time.time(),finished=None,
               checkpoint_version=INDEX_CHECKPOINT_VERSION,pages={},anchors={},completed_kinds=[],retries=0,
               roots=list(roots))
    if resume:
        saved=db.execute("SELECT state FROM index_progress WHERE mode=? AND run=?",(mode,run)).fetchone()
        if not saved: raise ValueError("No saved index checkpoint; use Restart index cross-check")
        old=json.loads(saved[0])
        if old.get("checkpoint_version")!=INDEX_CHECKPOINT_VERSION or old.get("scope")!=index_mode or old.get("roots")!=list(roots):
            raise ValueError("Saved index checkpoint predates resumable pages or has different roots/scope; use Restart index cross-check")
        state=old
        state.update(phase="running",finished=None,error=None,retry=None,resumed=True)
    resolved=[(root,os.path.realpath(root)) for root in roots]
    def checkpoint():
        state["updated"]=time.time()
        db.execute("INSERT OR REPLACE INTO index_progress VALUES(?,?,?)",(mode,run,json.dumps(state)))
    checkpoint();db.commit()
    def fetch(kind,page):
        for attempt in range(6):
            try:
                count,batch=api.object_page(kind,roots,page,include_tags=False)
                state["retry"]=None
                return count,batch
            except StashConnectionError as exc:
                if not exc.retryable or attempt==5: raise
                delay=2**(attempt+1)
                state["retries"]+=1
                state["retry"]={"attempt":attempt+1,"max":5,"delay":delay,"reason":str(exc),"page":page,"kind":kind}
                checkpoint();db.commit()
                log(f"Index request {kind} page {page}: {exc}; retry {attempt+1}/5 in {delay}s","w")
                time.sleep(delay)
    def add_batch(kind,batch):
        links=[];paths=[]
        for obj in batch:
            for path in paths_of(obj,kind):
                if not any(inside(path,root) and os.path.realpath(path)==os.path.join(real,os.path.relpath(path,root)) for root,real in resolved):
                    continue
                raw=os.fsencode(path)
                links.append((mode,run,raw,kind,str(obj["id"])))
                if not os.path.islink(path):
                    paths.append((mode,raw))
                    if kind=="file" and classify(raw)=="archive": state["archive_paths"]+=1
        if links: db.executemany("INSERT OR IGNORE INTO links VALUES(?,?,?,?,?)",links)
        if paths: state["unique_paths"]+=db.executemany("INSERT OR IGNORE INTO inventory_parts VALUES(?,?,1)",paths).rowcount
        state["counts"][kind]+=len(batch)
    try:
        for kind in kinds:
            state.update(kind=kind,kind_started=time.time(),kind_start_count=state["counts"][kind])
            checkpoint();db.commit()
            if isinstance(api,Stash):
                # Verify the last committed page and count before using an offset.
                # Stash does not supply a transactional snapshot: catalog edits
                # elsewhere can still evade this consistency check.
                last=state["pages"].get(kind,0)
                if resume and last:
                    count,batch=fetch(kind,last)
                    if count!=state["totals"][kind] or index_page_digest(batch)!=state["anchors"][kind]:
                        raise RuntimeError("Stash index changed since checkpoint; restart index cross-check")
                if kind in state["completed_kinds"]: continue
                page=last+1
                while True:
                    count,batch=fetch(kind,page)
                    if kind not in state["totals"]:
                        state["totals"][kind]=count
                        log(f"Stash index: {count:,} {kind} entries matching scan roots")
                    if count!=state["totals"][kind] or len(batch)!=max(0,min(500,count-(page-1)*500)):
                        raise RuntimeError("Stash index changed during pagination; restart index cross-check")
                    add_batch(kind,batch)
                    state["pages"][kind]=page
                    state["anchors"][kind]=index_page_digest(batch)
                    done=page*500>=count
                    if done: state["completed_kinds"].append(kind)
                    checkpoint();db.commit()
                    n=state["counts"][kind]
                    if n%1000==0 or done: log(f"Cross-checked {n:,} Stash {kind} entries")
                    if done: break
                    page+=1
            else:
                # In-process test/adaptor iterators lack page cursors.
                if resume: raise ValueError("Index source does not support resuming")
                batch=[]
                for obj in api.objects(kind,roots):
                    batch.append(obj)
                    if len(batch)==500:
                        add_batch(kind,batch);checkpoint();db.commit();batch=[]
                add_batch(kind,batch)
                state["totals"][kind]=state["counts"][kind]
                state["completed_kinds"].append(kind)
                checkpoint();db.commit()
        state["indexed_only_paths"]=db.execute("""SELECT COUNT(*) FROM inventory_parts i WHERE i.mode=? AND i.source=1
            AND NOT EXISTS(SELECT 1 FROM inventory_parts p WHERE p.mode=i.mode AND p.source=0 AND p.path=i.path)""",(mode,)).fetchone()[0]
        state.update(phase="done",finished=time.time(),retry=None,error=None)
        db.execute("UPDATE inventory_cache SET index_at=? WHERE mode=?",(now(),mode))
        db.execute("INSERT OR REPLACE INTO index_cache_scope VALUES(?,?)",(mode,index_mode))
        db.execute("UPDATE runs SET index_complete=1 WHERE mode=? AND run=?",(mode,run))
        checkpoint();db.commit()
        return True
    except BaseException as exc:
        db.rollback()
        saved=db.execute("SELECT state FROM index_progress WHERE mode=? AND run=?",(mode,run)).fetchone()
        if saved: state=json.loads(saved[0])
        state.update(phase="interrupted" if isinstance(exc,KeyboardInterrupt) else "failed",finished=time.time(),retry=None,error=clean(exc,500))
        checkpoint();db.commit()
        if isinstance(exc,KeyboardInterrupt): raise
        log("Index cross-check incomplete; filesystem scan will continue: "+clean(exc),"w")
        return False


def index_only(store,api,mode,restart=False):
    """Preserve scan identity and media results; refresh only index associations."""
    db=store.db
    row=db.execute("SELECT run,roots,index_complete FROM runs WHERE mode=?",(mode,)).fetchone()
    if not row: raise ValueError("Run a media check first to establish the scan roots")
    run,roots_json,complete=row
    roots=json.loads(roots_json)
    scope=run_index_mode(db,mode,run)
    if scope=="none": raise ValueError("Saved scan has no Stash index scope; run a check with cross-check enabled")
    cache=db.execute("SELECT roots,physical_at,legacy FROM inventory_cache WHERE mode=?",(mode,)).fetchone()
    if not cache or json.loads(cache[0])!=roots or not cache[1] or cache[2]:
        raise ValueError("A complete separate filesystem inventory is required")
    if not all(os.path.isdir(root) for root in roots): raise ValueError("Saved scan roots are not all available")
    if complete and not restart: raise ValueError("Index cross-check already complete; use Restart index cross-check to refresh")
    if not restart:
        saved=db.execute("SELECT state FROM index_progress WHERE mode=? AND run=?",(mode,run)).fetchone()
        meta=json.loads(saved[0]) if saved else {}
        if meta.get("checkpoint_version")!=INDEX_CHECKPOINT_VERSION or meta.get("scope")!=scope or meta.get("roots")!=roots:
            raise ValueError("This saved index has no compatible page checkpoint; use Restart index cross-check once")
    with open(os.path.join(store.directory,mode+"-index.lock"),"a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        db.execute("UPDATE runs SET index_complete=0 WHERE mode=? AND run=?",(mode,run))
        db.execute("UPDATE inventory_cache SET index_at=NULL WHERE mode=?",(mode,))
        db.execute("DELETE FROM index_cache_scope WHERE mode=?",(mode,))
        if restart:
            db.execute("DELETE FROM links WHERE mode=?",(mode,))
            db.execute("DELETE FROM inventory_parts WHERE mode=? AND source=1",(mode,))
            db.execute("DELETE FROM index_progress WHERE mode=? AND run=?",(mode,run))
        db.commit()
        ok=index_phase(db,api,mode,run,roots,scope,resume=not restart)
        # Leave newly indexed paths unvalidated: next ordinary fast resume
        # merges the cached inventories and checks only unfinished/changed files.
        pending=db.execute("""SELECT COUNT(*) FROM inventory_parts i WHERE i.mode=? AND i.source=1
            AND NOT EXISTS(SELECT 1 FROM records r WHERE r.mode=i.mode AND r.seen=? AND r.path=i.path)""",(mode,run)).fetchone()[0]
        row=db.execute("SELECT state FROM index_progress WHERE mode=? AND run=?",(mode,run)).fetchone()
        state=json.loads(row[0]);state["pending_media"]=pending
        db.execute("UPDATE index_progress SET state=? WHERE mode=? AND run=?",(json.dumps(state),mode,run))
        if ok and pending:
            db.execute("UPDATE runs SET completed=0 WHERE mode=? AND run=?",(mode,run))
        scan_row=db.execute("SELECT state FROM scan_progress WHERE mode=? AND run=?",(mode,run)).fetchone()
        if scan_row:
            scan_state=json.loads(scan_row[0])
            if ok:
                scan_state["file_types"]=saved_file_types(db,mode,run,scan_state,include_index=True)
                scan_state["total"]=sum(v["found"] for v in scan_state["file_types"].values())
                scan_state["discovered"]=scan_state["total"]
                scan_state["reconciling"]=True
                if pending and scan_state.get("phase")=="done": scan_state["phase"]="incomplete"
            scan_state["index_at"]=db.execute("SELECT index_at FROM inventory_cache WHERE mode=?",(mode,)).fetchone()[0]
            scan_state["index_reused"]=False
            db.execute("UPDATE scan_progress SET state=? WHERE mode=? AND run=?",(json.dumps(scan_state),mode,run))
        db.commit()
        return {**store.export(mode),"indexed_pending_media":pending}

def start_index_worker(store,api,mode,run,roots,index_mode="full",resume=False):
    # Separate process: the decoder launcher uses Linux preexec_fn and must
    # remain single-threaded. Credentials travel only over a private stdin pipe.
    payload=dict(directory=store.directory,connection=api.connection,mode=mode,run=run,roots=roots,index_mode=index_mode,resume=resume)
    proc=subprocess.Popen([sys.executable,os.path.abspath(__file__),"--index-worker"],
                          stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,
                          preexec_fn=child_guard if LIBC else None)
    try:
        proc.stdin.write(json.dumps(payload).encode())
        proc.stdin.close()
    except BaseException:
        stop_index_worker(proc)
        raise
    return proc


def stop_index_worker(proc):
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try: proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill();proc.wait()


def index_worker_main(payload):
    db=sqlite3.connect(os.path.join(payload["directory"],"integrity.sqlite3"),timeout=30)
    try:
        db.execute("PRAGMA synchronous=FULL")
        with open(os.path.join(payload["directory"],payload["mode"]+"-index.lock"),"a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return index_phase(db,Stash(payload["connection"]),payload["mode"],payload["run"],payload["roots"],payload.get("index_mode","full"),resume=payload.get("resume",False))
    finally:
        db.close()


def inventory_batches(db,mode,run,remaining_only=False,batch_size=500,lane=None):
    """Keyset batches close each read cursor before either process writes."""
    last=None
    while True:
        where=[];params=[]
        if last is not None:
            where.append("i.path>?");params.append(last)
        if remaining_only:
            where.append("NOT EXISTS (SELECT 1 FROM records r WHERE r.mode=? AND r.path=i.path AND r.seen=?)")
            params.extend((mode,run))
        if lane is not None:
            where.append("integrity_lane(i.path)=?");params.append(lane)
        sql="SELECT i.path FROM inventory i"+(" WHERE "+" AND ".join(where) if where else "")+" ORDER BY i.path LIMIT ?"
        batch=db.execute(sql,[*params,batch_size]).fetchall()
        if not batch: return
        last=batch[-1][0]
        yield from batch


class PauseRequested(KeyboardInterrupt):
    pass


def continuation_checkpoint(store,mode,roots):
    db=store.db
    row=db.execute("SELECT mode,run,roots,completed FROM runs ORDER BY CAST(run AS INTEGER) DESC LIMIT 1").fetchone()
    if not row or row[0]!=mode or row[3] or json.loads(row[2])!=roots:
        raise ValueError("Only the latest unfinished scan with the same roots can continue; use normal resume otherwise")
    saved=db.execute("SELECT state FROM scan_progress WHERE mode=? AND run=?",(mode,row[1])).fetchone()
    state=json.loads(saved[0]) if saved else {}
    cache=db.execute("SELECT roots,physical_at,legacy FROM inventory_cache WHERE mode=?",(mode,)).fetchone()
    if not cache or not cache[1] or cache[2] or json.loads(cache[0])!=roots or not state.get("check_started") or state.get("total") is None or not state.get("file_types"):
        raise ValueError("Inventory was not fully prepared; use normal resume")
    if state.get("action") not in {"full","quick","retry","fresh",*RESUME_ACTIONS}:
        raise ValueError("Saved scan settings unavailable; use normal resume")
    checked,reused=db.execute("SELECT checked,reused FROM runs WHERE mode=?",(mode,)).fetchone()
    if state.get("checked")!=checked or state.get("reused")!=reused:
        raise ValueError("Saved progress counters are inconsistent; use normal resume to preserve accurate totals")
    return state


def scan(store,roots,api,action,ffprobe,ffmpeg,threads,timeout,parallel=None,gpus=(),devices=None,patterns=None,requested=None,index_mode="full",cpu_video=False,archive_worker=False,continuing=False,background=False):
    mode,skip_files,skip_index=RESUME_ACTIONS.get(action,("quick" if action=="quick" else "full",False,False))
    if index_mode not in INDEX_MODES: raise ValueError("Invalid Stash cross-check mode")
    if index_mode=="none": skip_index=False
    if parallel is None: parallel=isinstance(api,Stash)
    parallel=bool(parallel and not skip_index and index_mode!="none")
    # Separate from the global task lock, so export/tag tasks cannot look like scans.
    with open(os.path.join(store.directory,mode+"-progress.lock"),"a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return scan_with_progress(store,roots,api,action,ffprobe,ffmpeg,threads,timeout,mode,skip_files,skip_index,parallel,gpus,devices,patterns,requested,index_mode,cpu_video,archive_worker,continuing,background)


def scan_with_progress(store,roots,api,action,ffprobe,ffmpeg,threads,timeout,mode,skip_files=False,skip_index=False,parallel=False,gpus=(),devices=None,patterns=None,requested=None,index_mode="full",cpu_video=False,archive_worker=False,continuing=False,background=False):
    db=store.db
    patterns=marker_patterns() if patterns is None else patterns
    previous=None
    config={"version":VERSION,"threads":threads,"timeout":timeout,"patterns":sorted(patterns),"devices":devices or {},"ffprobe":ffprobe,"ffmpeg":ffmpeg}
    if continuing:
        previous=continuation_checkpoint(store,mode,roots)
        if previous.get("validation_config") and previous["validation_config"]!=config:
            raise ValueError("Validation settings changed; use normal resume to revalidate previous results")
        action=previous["action"]
        index_mode=previous.get("index_mode","full")
        skip_files=True
        skip_index=True
        run=store.run_id(mode)
        # Resume a compatible unfinished index in parallel. A changed index
        # fails its existing count / boundary checks; media continues regardless.
        index_row=db.execute("SELECT state FROM index_progress WHERE mode=? AND run=?",(mode,run)).fetchone()
        idx=json.loads(index_row[0]) if index_row else {}
        index_complete=db.execute("SELECT index_complete FROM runs WHERE mode=?",(mode,)).fetchone()[0]
        parallel=bool(isinstance(api,Stash) and index_mode!="none" and not index_complete and idx.get("checkpoint_version")==INDEX_CHECKPOINT_VERSION and idx.get("roots")==roots and idx.get("scope")==index_mode)
        telemetry=ScanProgress(db,mode,run)
        telemetry.state=previous
        telemetry.state["paused_total"]=previous.get("paused_total",0)+max(0,time.time()-(previous.get("finished") or previous["updated"]))
    else:
        if skip_files or skip_index:
            prepare_resume(store,roots,mode,skip_files,skip_index,index_mode)
        run=str(time.time_ns())
        if skip_index:
            db.execute("UPDATE links SET run=? WHERE mode=?",(run,mode))
        db.execute("INSERT OR REPLACE INTO runs VALUES(?,?,?,?,0,0,0,0,0,0)",
                   (mode,run,json.dumps(roots),now()))
        telemetry=ScanProgress(db,mode,run)
    # CPU-only keeps its original single sequential media pass. When CPU is
    # also selected with an available GPU, give it a dedicated video slot.
    archive_worker=bool(archive_worker and mode=="full")
    video_slots=tuple(gpus)+(("cpu_video",) if (cpu_video and gpus) or (archive_worker and not gpus) else ()) if mode=="full" else ()
    requested_gpus=tuple(gpus if requested is None else requested)
    video_requested=(("cpu",) if cpu_video or not requested_gpus else ())+requested_gpus if mode=="full" else ()
    video_workers=tuple("cpu" if slot=="cpu_video" else slot for slot in video_slots) or (("cpu",) if mode=="full" else ())
    telemetry.update(inventory_reused=skip_files,index_reused=previous.get("index_reused",False) if previous else skip_index,parallel_index=parallel,index_mode=index_mode,action=action,roots=roots,background=background,continued=continuing,finished=None,validation_config=config,
                     gpu_mode=list(gpus),gpu_requested=list(requested_gpus),gpu_active={},cpu_video_active=None,
                     video_requested=list(video_requested),video_workers=list(video_workers),archive_worker=archive_worker,archive_active=None,decoder_counts=previous.get("decoder_counts",{}) if previous else {},
                     intel_backend=(devices or {}).get("intel_backend","vaapi"),resident=bool((devices or {}).get("resident")))
    db.commit()
    log("Scan roots: " + "; ".join(roots))
    progress(0)
    worker=None
    pending={}
    try:
        if continuing:
            skipped,errors,index_complete=db.execute("SELECT skipped,walk_errors,index_complete FROM runs WHERE mode=?",(mode,)).fetchone()
            # The original inventory is still owned by this run; include any
            # index paths discovered before interruption without re-enumeration.
            if index_mode!="none":
                merge_index_inventory(db,mode,telemetry)
            total=db.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]
            telemetry.check_clock=time.monotonic()-float(previous.get("check_elapsed",0))
            telemetry.update(phase="checking",total=total,discovered=total,check_elapsed_at=time.time(),
                             current=None,current_size=None,cpu_active=None, gpu_active={},cpu_video_active=None,archive_active=None)
            db.commit()
            log("Continuing original checkpoint; completed files are not stat'ed or decoded again")
        else:
            skipped,errors,index_complete=inventory(store,roots,api,mode,run,telemetry,skip_files,skip_index,parallel,index_mode)
            if parallel:
                # Ensure SQLite waits briefly for bounded index batch commits.
                db.execute("PRAGMA busy_timeout=30000")
            db.execute("UPDATE runs SET walk_errors=?,index_complete=?,skipped=? WHERE mode=?",
                       (errors,int(index_complete),skipped,mode));db.commit()
            with open(os.path.join(store.directory,mode+"-walk-errors.csv.tmp"),"w",encoding="utf-8",newline="") as f:
                writer=csv.writer(f);writer.writerow(["path","error"]);writer.writerows(db.execute("SELECT path,error FROM walk_errors"))
            os.replace(os.path.join(store.directory,mode+"-walk-errors.csv.tmp"),os.path.join(store.directory,mode+"-walk-errors.csv"))
            total=db.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]
            log(f"Inventory ready: {total:,} files; {errors} walk errors")
            telemetry.begin_checks(total)
            db.commit()
        if parallel:
            try:
                worker=start_index_worker(store,api,mode,run,roots,index_mode,resume=True) if continuing else start_index_worker(store,api,mode,run,roots,index_mode)
                log("Stash index cross-check running in parallel with media checks")
            except Exception as exc:
                log("Could not start index worker; continuing filesystem checks: "+clean(exc),"w")
        checked,reused,flagged,checked_bytes,reused_bytes=(tuple(previous.get(k,0) for k in ("checked","reused","flagged","checked_bytes","reused_bytes")) if previous else (0,0,0,0,0))
        last=0
        resolved_roots=[(root,os.path.realpath(root)) for root in roots]
        progress_floor=0.05
        counts=collections.Counter(previous.get("decoder_counts",{}) if previous else {})
        worker_stats={slot:dict(bytes=0,files=0,samples=[]) for slot in ("cpu",*video_slots,*(("archive",) if archive_worker else ()))}
        if previous:
            for slot,statdata in previous.get("worker_stats",{}).items():
                worker_stats[slot]=dict(bytes=statdata["bytes"],files=statdata["files"],samples=[])
        telemetry.update(worker_stats=worker_stats)
        db.commit()
        def record_work(slot,st,started=None,job=None):
            slot=slot or "cpu"
            data=worker_stats.setdefault(slot,dict(bytes=0,files=0,samples=[]))
            completed=data["bytes"]
            end=time.time()
            if started is not None:
                add_sample(data["samples"],started,completed)
            if job:
                for t,v in job.get("work_samples",[]):
                    add_sample(data["samples"],t,completed+v)
            data["bytes"]+=st.st_size if st else 0
            data["files"]+=1
            add_sample(data["samples"],end,data["bytes"])
        def publish():
            active={gpu:{"path":display_path(job[1]),"size":job[2].st_size,"started":job[3],"token":job[4],"kind":classify(job[1])} for gpu,job in pending.items()}
            telemetry.update(gpu_active={slot:job for slot,job in active.items() if slot in ("intel","nvidia")},
                             cpu_video_active=active.get("cpu_video"),archive_active=active.get("archive"),
                             cpu_active=active.get("cpu"),decoder_counts=dict(counts),worker_stats=worker_stats)
        def commit_result(raw,st,status,detail,reuse=False,slot=None,started=None,job=None):
            nonlocal checked,reused,flagged,checked_bytes,reused_bytes,last
            if reuse:
                store.mark_reused(mode,raw,run,commit=False);reused+=1;reused_bytes+=st.st_size
            else:
                if st:
                    try:
                        if signature(os.lstat(os.fsdecode(raw)))!=signature(st):
                            status,detail="CHANGED","File changed during validation"
                    except OSError:
                        status,detail="CHANGED","File disappeared during validation"
                store.put(mode,raw,st,status,detail,run,commit=False);checked+=1;checked_bytes+=st.st_size if st else 0
                record_work(slot,st,started,job)
                if slot=="archive" and classify(raw)!="archive":
                    counts["adaptive_"+classify(raw)]+=1
                if status in GPU_OK:
                    counts["nvidia" if status=="DECODE_OK_CUDA" else "intel"]+=1
                elif "Software fallback from " in detail:
                    counts["fallback"]+=1
                elif status=="DECODE_OK":
                    counts["cpu_video" if slot=="cpu_video" else "archive_video" if slot=="archive" and classify(raw)=="video" else "software"]+=1
                elif status=="ARCHIVE_CRC_OK" and slot=="archive":
                    counts["archive_crc"]+=1
            type_state=telemetry.state["file_types"][classify(raw)]
            type_state["processed"]+=1
            type_state["reused" if reuse else "checked"]+=1
            if status in FLAG:
                flagged+=1
                if not reuse: log(f"{status}: {display_path(raw)} - {detail}","w")
            db.execute("UPDATE runs SET checked=?,reused=? WHERE mode=?",(checked,reused,mode))
            telemetry.checked(checked,reused,flagged,checked_bytes,reused_bytes)
            publish()
            db.commit()
            t=time.monotonic()
            i=checked+reused
            if t-last>=3 or i==total:
                progress(max(progress_floor,0.05+(0.85 if parallel and not telemetry.state.get("reconciling") else 0.94)*i/max(1,total)))
                log(f"{i:,}/{total:,} | checked {checked:,} | resumed {reused:,} | review {flagged:,}")
                last=t

        def collect(gpu):
            proc,raw,st,started,token=pending[gpu]
            out,_=proc.communicate()
            del pending[gpu]
            if proc.returncode:
                raise RuntimeError("Media worker exited unexpectedly; resume to retry unfinished files")
            try:
                status,detail=json.loads(out)
            except (ValueError,TypeError):
                raise RuntimeError("Invalid media worker result; resume to retry unfinished files") from None
            job=worker_progress_snapshot(store.directory,mode,run,gpu,{"token":token}) if time.time()-started>=1 else None
            commit_result(raw,st,status,detail,slot=gpu,started=started,job=job)

        def prepare(raw):
            path=os.fsdecode(raw)
            st=None
            kind=classify(raw)
            try:
                if not any(inside(path,root) and os.path.realpath(path)==os.path.join(real,os.path.relpath(path,root)) for root,real in resolved_roots):
                    status,detail="CHANGED","Path no longer resolves within its scan root without symlinks"
                else:
                    st=os.lstat(path)
                if st is not None and not stat.S_ISREG(st.st_mode):
                    status,detail="CHANGED","Not a regular file at check time"
                    st=None
            except FileNotFoundError:
                status,detail="MISSING","Indexed or inventoried path now missing"
            except OSError as exc:
                status,detail="STAT_ERROR",clean(exc)
            if st is None:
                commit_result(raw,None,status,detail)
                return None
            stamp=json.dumps([VERSION,*signature(st)])
            old=db.execute("SELECT stamp,status FROM records WHERE mode=? AND path=?",(mode,raw)).fetchone()
            marker=ignored_marker(path,kind,st.st_size,patterns)
            reuse=old and old[0]==stamp and action!="fresh" and old[1] not in ("CHANGED","MISSING","STAT_ERROR") and (action!="retry" or old[1] in GOOD)
            torrent=torrent_placeholder(path,kind,st.st_size)
            if reuse and ((old[1]=="IGNORED_MARKER")!=marker or (old[1] in GPU_OK and not gpus)
                          or (torrent and old[1] in ("ZERO_BYTES","READ_OK_UNVERIFIED") and old[1]!=torrent)):
                reuse=False
            if reuse:
                commit_result(raw,st,old[1],"",True)
                return None
            if st.st_size>=500*1024**2:
                log(f"Checking {display_path(raw)} ({st.st_size/1e9:.2f} GB)")
            return (raw,path,st,kind)

        def launch(slot,job):
            raw,path,st,kind=job
            args=[path,kind,mode,ffprobe,ffmpeg,threads,timeout,slot if slot in ("intel","nvidia") else None,devices,list(patterns)]
            proc=subprocess.Popen([sys.executable,os.path.abspath(__file__),"--media-worker"],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=None,preexec_fn=child_guard if LIBC else None)
            token=str(time.time_ns())
            pending[slot]=(proc,raw,st,time.time(),token)
            proc.stdin.write(json.dumps({"args":args,"signature":signature(st),"telemetry":[store.directory,mode,run,slot,token]}).encode())
            proc.stdin.close();proc.stdin=None
            publish();db.commit()

        def check_inline(job):
            raw,path,st,kind=job
            token=str(time.time_ns())
            started=time.time()
            telemetry.update(current=display_path(raw),current_size=st.st_size,current_started=started,
                             cpu_active={"path":display_path(raw),"size":st.st_size,"started":started,"token":token,"kind":kind})
            db.commit()
            reporter=WorkerProgress(store.directory,mode,run,"cpu",token,st.st_size,kind)
            status,detail=inspect(path,st,kind,mode,ffprobe,ffmpeg,threads,timeout,None,None,patterns,reporter)
            commit_result(raw,st,status,detail,started=started,job=reporter.state)

        def harvest():
            for slot in list(pending):
                if pending[slot][0].poll() is not None:
                    collect(slot)

        def await_worker():
            while pending and not any(job[0].poll() is not None for job in pending.values()):
                time.sleep(.1)
            harvest()

        def priority_checks(remaining_only):
            # Exclusive typed lanes share bounded keyset iterators. Both CPU
            # workers consume from the same cursors, including on reconciliation.
            db.create_function("integrity_lane",1,classify,deterministic=True)
            lanes={kind:iter(inventory_batches(db,mode,run,remaining_only,lane=kind))
                   for kind in FILE_KINDS}
            exhausted=set()
            heads={}
            media_kinds=("image","audio","other")

            def peek(kind):
                if kind not in exhausted and kind not in heads:
                    row=next(lanes[kind],None)
                    if row is None: exhausted.add(kind)
                    else: heads[kind]=row[0]
                return heads.get(kind)

            def take(kind):
                raw=peek(kind)
                if raw is None: return None
                del heads[kind]
                return prepare(raw)

            def next_job(kind,limit=64):
                for _ in range(limit):
                    if peek(kind) is None: return None
                    job=take(kind)
                    if job is not None: return job
                return None

            def next_media():
                # Preserve the CPU media worker's original path order.
                for _ in range(64):
                    candidates=[(raw,kind) for kind in media_kinds if (raw:=peek(kind)) is not None]
                    if not candidates: return None
                    job=take(min(candidates)[1])
                    if job is not None: return job
                return None

            while pending or len(exhausted)<len(lanes):
                harvest()
                before=checked+reused
                launched=False
                if "archive" not in pending and "archive" not in exhausted:
                    job=next_job("archive")
                    if job: launch("archive",job);launched=True
                for slot in video_slots:
                    if slot not in pending:
                        job=next_job("video")
                        if job: launch(slot,job);launched=True
                if "cpu" not in pending:
                    job=next_media()
                    if job:
                        # Avoid a Python process per tiny image on this worker.
                        if job[2].st_size>=32*1024**2 or job[3]=="audio":
                            launch("cpu",job);launched=True
                        else:
                            check_inline(job)
                # All archive assignments must be committed before assisting.
                # Re-evaluate after each reused/missing/fresh result, never
                # preempt an active file, and ignore exhausted/in-flight lanes.
                if "archive" in exhausted and "archive" not in pending:
                    for _ in range(64):
                        kind=adaptive_kind(telemetry.state["file_types"],
                                           [k for k in FILE_KINDS if k!="archive" and peek(k) is not None])
                        if kind is None: break
                        job=take(kind)
                        if job:
                            launch("archive",job);launched=True
                            break
                if pending and not launched and checked+reused==before:
                    await_worker()

        def check_files(remaining_only=False):
            if archive_worker:
                priority_checks(remaining_only)
                return
            for (raw,) in inventory_batches(db,mode,run,remaining_only):
                harvest()
                job=prepare(raw)
                if not job: continue
                if mode=="full" and job[3]=="video" and job[2].st_size and video_slots:
                    if all(slot in pending for slot in video_slots): await_worker()
                    slot=next(slot for slot in video_slots if slot not in pending)
                    launch(slot,job)
                else:
                    check_inline(job)
            while pending: await_worker()
        check_files(remaining_only=continuing)
        if parallel:
            progress_floor=0.90 if total else 0.05
            if worker is not None and worker.poll() is None:
                telemetry.update(phase="waiting_index",current=None,current_size=None)
                db.commit()
                log("Physical file checks finished; waiting for Stash index")
            waiting_start=time.monotonic()
            code=worker.wait() if worker is not None else 1
            telemetry.check_clock+=time.monotonic()-waiting_start
            worker=None
            # If the worker died unexpectedly, partial links remain unknown.
            index_complete=bool(code==0 and db.execute("SELECT index_complete FROM runs WHERE mode=? AND run=?",(mode,run)).fetchone()[0])
            if not index_complete:
                db.execute("UPDATE runs SET index_complete=0 WHERE mode=? AND run=?",(mode,run))
                db.execute("UPDATE inventory_cache SET index_at=NULL WHERE mode=?",(mode,))
                failed=db.execute("SELECT state FROM index_progress WHERE mode=? AND run=?",(mode,run)).fetchone()
                meta=json.loads(failed[0]) if failed else dict(kind="file" if index_mode=="archive" else "scene",counts={},totals={},scope=index_mode,started=time.time(),kind_started=time.time())
                if meta.get("phase") not in ("failed","interrupted"):
                    meta.update(phase="failed",finished=time.time(),updated=time.time(),error=f"Index worker exited with code {code}")
                    db.execute("INSERT OR REPLACE INTO index_progress VALUES(?,?,?)",(mode,run,json.dumps(meta)))
                log("Stash index incomplete; processing any indexed paths already discovered","w")
            index_at=db.execute("SELECT index_at FROM inventory_cache WHERE mode=?",(mode,)).fetchone()[0]
            merge_index_inventory(db,mode,telemetry)
            total=db.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]
            telemetry.update(phase="checking",total=total,discovered=total,index_at=index_at,reconciling=True,check_elapsed_at=time.time(),check_elapsed=max(0,time.monotonic()-telemetry.check_clock))
            db.commit()
            log(f"Reconciling inventory: {max(0,total-checked-reused):,} additional indexed paths")
            check_files(remaining_only=True)
        # If a mount disappeared mid-run, do not present the scan as complete.
        roots_present=all(os.path.isdir(root) for root in roots)
        complete=errors==0 and roots_present
        telemetry.update(phase="export",current=None,current_size=None)
        db.execute("UPDATE runs SET completed=? WHERE mode=?",(int(complete),mode));db.commit()
        result=store.export(mode)
        telemetry.update(phase="done" if complete else "incomplete",finished=time.time())
        db.commit()
    except BaseException as exc:
        # Keep partial checkpoints and distinguish stopped scans from live work.
        db.rollback()
        for proc,*_ in pending.values():
            if proc.poll() is None: proc.kill()
            proc.wait()
            if proc.stdout: proc.stdout.close()
            if proc.stdin: proc.stdin.close()
        pending.clear()
        saved_progress=db.execute("SELECT state FROM scan_progress WHERE mode=? AND run=?",(mode,run)).fetchone()
        if saved_progress:
            telemetry.state=json.loads(saved_progress[0])
        stop_index_worker(worker)
        telemetry.update(phase="paused" if isinstance(exc,PauseRequested) else "interrupted",finished=time.time(),
                         current=None,current_size=None,cpu_active=None,gpu_active={},cpu_video_active=None,archive_active=None)
        db.commit()
        # CSV exports are deliberately deferred on interruption. SQLite is
        # authoritative and all committed file results remain available.
        raise
    return result

def fresh_status(store,path,run):
    row=store.db.execute("SELECT status,stamp FROM records WHERE mode='full' AND path=? AND seen=?",
                         (os.fsencode(path),run)).fetchone()
    if not row:
        return None
    status,stamp=row
    try:
        current=os.lstat(path)
        if not stat.S_ISREG(current.st_mode) or json.dumps([VERSION,*signature(current)])!=stamp:
            return None
    except FileNotFoundError:
        return "MISSING" if status=="MISSING" else None
    except OSError:
        return None
    return status

def apply_tags(store,api,tag_passed=False):
    row=store.db.execute("SELECT run,completed,index_complete,roots FROM runs WHERE mode='full'").fetchone()
    if not row or not row[1] or not row[2]:
        raise RuntimeError("Tagging requires a complete full scan with a successful Stash index cross-check")
    run=row[0]
    scope=run_index_mode(store.db,"full",run)
    if scope!="full":
        raise RuntimeError("Tagging requires full object cross-check coverage; archive-aware, scenes-only and filesystem-only scans do not apply tags")
    roots=json.loads(row[3])
    if not all(os.path.isdir(root) for root in roots):
        raise RuntimeError("A previously scanned root is no longer available; rescan before tagging")
    # Read fresh object metadata (not a stale tag list from the scan), then use
    # additive/removal mutations to avoid replacing unrelated user tags.
    groups=collections.defaultdict(list)
    known={}
    changed=0
    def flush():
        nonlocal changed
        for (kind,op,tags),ids in list(groups.items()):
            api.bulk_tags(kind,ids,list(tags),op);changed+=len(ids)
        groups.clear()
    for kind in ("scene","image"):
        n=0
        for obj in api.objects(kind, roots):
            paths=paths_of(obj,kind)
            statuses=[fresh_status(store,p,run) for p in paths]
            if not statuses or any(s is None for s in statuses):
                continue # partial object coverage or changed since scan: do not alter tags
            # Byte-readable files or CRC-only gallery archives do not provide
            # definitive per-object image results. Do not flood Stash with tags
            # for otherwise good galleries, or clear existing review tags.
            issues=[STATUS_TAG[s] for s in statuses if s in FLAG]
            if not issues and any(s!="DECODE_OK" for s in statuses):
                continue
            worst=max(issues,key=lambda t:SEVERITY[t]) if issues else "passed"
            target=TAG_NAMES[worst] if worst!="passed" or tag_passed else None
            existing={t["name"]:str(t["id"]) for t in obj.get("tags",[]) if t["name"] in TAG_NAMES.values()}
            oid=str(obj["id"])
            if target and target not in existing:
                if target not in known:
                    known[target]=api.find_tag(target)
                groups[(kind,"ADD",(known[target],))].append(oid)
            remove=tuple(sorted(id_ for name,id_ in existing.items() if name!=target))
            if remove:
                groups[(kind,"REMOVE",remove)].append(oid)
            n+=1
            if n%500==0:
                flush()
        flush()
    log(f"Applied integrity metadata updates: {changed:,} object operations")
    return {"tag_operations":changed}

# Reporting-only classifications. Never downgrade an existing scan result.
TIMESTAMP_MESSAGE = re.compile(
    r"(?:\[[^\]]*\]\s*)?application provided invalid, non[- ]monotonically increasing dts to muxer in stream \d+:\s*-?\d+\s*>=\s*-?\d+",
    re.I)
REPEATED_MESSAGE = re.compile(r"last message repeated \d+ times?",re.I)
REVIEW_TABLE = """CREATE TABLE IF NOT EXISTS review_ack(
    mode TEXT NOT NULL,path BLOB NOT NULL,stamp TEXT NOT NULL,status TEXT NOT NULL,
    detail TEXT NOT NULL,checked TEXT NOT NULL,acknowledged TEXT NOT NULL,
    PRIMARY KEY(mode,path))"""
ACK_MATCH = ("a.mode=r.mode AND a.path=r.path AND a.stamp=r.stamp AND "
             "a.status=r.status AND a.detail=r.detail AND a.checked=r.checked")
TOLERANT_TABLE = """CREATE TABLE IF NOT EXISTS tolerant_checks(
    path BLOB PRIMARY KEY, stamp TEXT NOT NULL, strict_status TEXT NOT NULL,
    strict_detail TEXT NOT NULL, strict_checked TEXT NOT NULL, version INTEGER NOT NULL,
    result TEXT NOT NULL, detail TEXT NOT NULL, checked TEXT NOT NULL)"""
TOLERANT_VERSION = 1
TOLERANT_MATCH = ("r.mode='full' AND t.path=r.path AND t.stamp=r.stamp AND "
                  "t.strict_status=r.status AND t.strict_detail=r.detail AND t.strict_checked=r.checked "
                  "AND t.version="+str(TOLERANT_VERSION))
TOLERANT_ELIGIBLE = ("r.mode='full' AND ((r.kind='video' AND "
                     "r.status IN ('DECODE_REVIEW','PROBE_REVIEW','DECODE_TIMEOUT','UNSUPPORTED_MEDIA')) OR "
                     "(r.kind='archive' AND r.status IN ('ARCHIVE_REVIEW','UNSUPPORTED_MEDIA')))")
ARCHIVE_PASS_STATS = """CREATE TABLE IF NOT EXISTS tolerant_archive_stats(
    path BLOB PRIMARY KEY,total INTEGER,passed INTEGER NOT NULL,failed INTEGER NOT NULL,
    unverified INTEGER NOT NULL,structural TEXT NOT NULL)"""
ARCHIVE_PASS_MEMBERS = """CREATE TABLE IF NOT EXISTS tolerant_archive_members(
    path BLOB NOT NULL,member_index INTEGER NOT NULL,name TEXT NOT NULL,result TEXT NOT NULL,
    detail TEXT NOT NULL,PRIMARY KEY(path,member_index))"""

def tolerant_archive(path,record_error=lambda *args:None,report=lambda *args:None):
    """Second-pass ZIP CRC check, streamed per member, no size or count cap.
    Directories are counted as members too. Nothing is extracted or rewritten.
    Central-directory failure prevents listing members; do not guess salvageability."""
    counts={"total":None,"passed":0,"failed":0,"unverified":0,"structural":""}
    structural_status="INCONCLUSIVE"
    try:
        with zipfile.ZipFile(path) as archive:
            entries=archive.infolist()
            counts["total"]=len(entries)
            last_report=time.monotonic()
            for index,entry in enumerate(entries,1):
                result="passed"
                reason=""
                try:
                    if entry.flag_bits & 1:
                        raise NotImplementedError("Encrypted member; not validated")
                    size=0
                    with archive.open(entry) as member:
                        while True:
                            data=member.read(BLOCK)
                            if not data: break
                            size+=len(data)
                    if size!=entry.file_size:
                        raise zipfile.BadZipFile(f"Expanded length {size} != declared {entry.file_size}")
                    if size==0 and entry.CRC!=0:
                        raise zipfile.BadZipFile("Invalid CRC-32 for empty member")
                except (NotImplementedError,RuntimeError) as exc:
                    result,reason="unverified",clean(exc,1000)
                except MemoryError:
                    raise
                except Exception as exc:
                    result,reason="failed",clean(exc,1000)
                counts[result]+=1
                if result!="passed":
                    record_error(index,display_path(entry.filename),result.upper(),reason)
                if time.monotonic()-last_report>=30:
                    report(index,counts["total"],counts)
                    last_report=time.monotonic()
    except MemoryError:
        raise
    except (NotImplementedError,RuntimeError) as exc:
        counts["structural"]="Unsupported archive: "+clean(exc,1000)
    except zipfile.BadZipFile as exc:
        structural_status="FAILED"
        counts["structural"]="ZIP directory unreadable (damaged or wrong archive format): "+clean(exc,1000)
    except OSError as exc:
        counts["structural"]="Archive could not be read: "+clean(exc,1000)
    except Exception as exc:
        counts["structural"]="Archive validation could not finish: "+clean(exc,1000)
    if counts["total"] is None or counts["structural"]:
        # A non-ZIP extension mismatch or unreadable directory can prevent any
        # reliable recovery estimate; preserve the original flag for review.
        return structural_status,counts["structural"] or "Could not list members",counts
    total=counts["total"]
    fraction=100*counts["passed"]/total if total else 100.0
    detail=(f"{counts['passed']:,}/{total:,} members CRC verified ({fraction:.2f}%); "
            f"{counts['failed']:,} failed; {counts['unverified']:,} not validated. "
            "CRC verification does not decode image contents.")
    status="FAILED" if counts["failed"] else "INCONCLUSIVE" if counts["unverified"] else "COMPLETE"
    return status,detail,counts


def tolerant_decode(path,ffprobe,ffmpeg,threads,timeout):
    """Tolerant software decode of each video/audio stream independently.
    The default FFmpeg recovery policy is retained; never suppress errors.
    Completion is evidence for review, not proof of visual/audio integrity."""
    try:
        probe=command([ffprobe,"-v","error","-protocol_whitelist","file,pipe",
            "-show_entries","stream=index,codec_type,codec_name,duration,nb_frames:stream_disposition=attached_pic:format=duration",
            "-of","json",path],120)
        info=json.loads(probe.stdout)
        streams=[v for v in info["streams"] if v.get("codec_type") in ("video","audio") and not v.get("disposition",{}).get("attached_pic",0)]
    except (OSError,subprocess.TimeoutExpired,ValueError,KeyError,TypeError):
        return "INCONCLUSIVE","Unable to establish stream metadata for the second pass"
    if not any(v.get("codec_type")=="video" for v in streams):
        return "INCONCLUSIVE","No primary video stream identified"
    def positive(value):
        try:
            v=float(value)
            return v if math.isfinite(v) and v>0 else None
        except (TypeError,ValueError): return None
    duration=positive(info.get("format",{}).get("duration"))
    messages=[]
    uncertain=False
    if probe.returncode or probe.stderr.strip():
        messages.append("Probe diagnostics: "+errtext(probe))
        uncertain=True
    for stream in streams:
        kind,index=stream.get("codec_type"),stream.get("index")
        if type(index) is not int or index<0:
            return "INCONCLUSIVE","Invalid stream index"
        expected=positive(stream.get("duration")) or duration
        try:
            code,errors,metrics=decode_command([ffmpeg,"-nostdin","-hide_banner","-loglevel","error",
                "-protocol_whitelist","file,pipe","-threads",str(threads),"-i",path,
                "-map",f"0:{index}","-sn","-dn",*(["-fps_mode","passthrough"] if kind=="video" else []),
                "-filter_threads","1","-filter_complex_threads","1","-nostats","-progress","pipe:1",
                "-f","null","-"],timeout or None)
        except (OSError,subprocess.TimeoutExpired) as exc:
            return "INCONCLUSIVE",f"Stream {index}: second pass could not finish: "+clean(exc,500)
        decoded=metrics.get("out_time_us",0)/1e6
        frames=metrics.get("frame",0)
        # Keep enough information to explain why a stream was prioritised.
        detail=f"Stream {index} ({kind}): decoded {decoded:.1f}s"+(f" / {expected:.1f}s" if expected else " (duration unknown)")
        diagnostic_text=clean(errors.decode("utf-8","replace"),600)
        if diagnostic_text: detail+="; "+diagnostic_text
        if code:
            return ("INCONCLUSIVE" if unsupported(diagnostic_text) else "FAILED"),detail+f"; FFmpeg exit {code}"
        if (kind=="video" and frames<=0) or decoded<=0:
            return "FAILED",detail+"; no decoded output"
        if expected is None:
            uncertain=True
        elif expected-decoded>max(2,expected*.01):
            return "FAILED",detail+"; output ended substantially before expected duration"
        expected_frames=positive(stream.get("nb_frames")) if kind=="video" else None
        if expected_frames and frames<expected_frames*.95:
            return "FAILED",detail+f"; only {frames} / {int(expected_frames)} video frames"
        messages.append(detail)
    if dvd_group(os.fsencode(path)):
        uncertain=True
        messages.append("Standalone DVD segment cannot establish navigation-aware playback")
    return ("INCONCLUSIVE" if uncertain else "COMPLETE"),clean(" | ".join(messages),1800)

def run_tolerant_review(store,ffprobe,ffmpeg,threads,timeout):
    db=store.db
    current=db.execute("SELECT run,roots,completed FROM runs WHERE mode='full'").fetchone()
    if not current or not current[2]:
        raise ValueError("Complete a full integrity check before running the second pass")
    run,roots,_=current
    roots=[(root,os.path.realpath(root)) for root in json.loads(roots)]
    db.execute(TOLERANT_TABLE)
    db.execute(ARCHIVE_PASS_STATS)
    db.execute(ARCHIVE_PASS_MEMBERS)
    db.commit()
    where="r.seen=? AND "+TOLERANT_ELIGIBLE+" AND NOT EXISTS(SELECT 1 FROM tolerant_checks t WHERE "+TOLERANT_MATCH+")"
    count=db.execute("SELECT COUNT(*) FROM records r WHERE "+where,(run,)).fetchone()[0]
    log(f"Second pass: {count:,} original video/archive findings without a current second-pass result")
    progress(0)
    done=0
    counts=collections.Counter()
    last=None
    while True:
        sql="SELECT r.path,r.stamp,r.status,r.detail,r.checked,r.kind FROM records r WHERE "+where
        args=[run]
        if last is not None:
            sql+=" AND r.path>?"
            args.append(last)
        rows=db.execute(sql+" ORDER BY r.path LIMIT 100",args).fetchall()
        if not rows: break
        for raw,stamp,status,detail,checked,kind in rows:
            last=raw
            path=os.fsdecode(raw)
            def unchanged():
                try:
                    return any(inside(path,root) and os.path.realpath(path)==os.path.join(real,os.path.relpath(path,root)) for root,real in roots) and stat.S_ISREG((st:=os.lstat(path)).st_mode) and json.dumps([VERSION,*signature(st)])==stamp
                except OSError: return False
            # Spool exceptions to disk while validating a large ZIP. Keep the
            # database write transaction short and do not retain a huge list in RAM.
            with tempfile.TemporaryFile(mode="w+t",encoding="utf-8",dir=store.directory) as failures:
                stats=None
                if not unchanged():
                    result,reason="INCONCLUSIVE","File missing, changed or outside saved scan roots; run a new strict check"
                elif kind=="archive":
                    def record_error(*values):
                        failures.write(json.dumps(values,ensure_ascii=True)+"\n")
                    def report(index,total,counts):
                        log(f"Archive second pass {index:,}/{total:,} members: {counts['passed']:,} verified, {counts['failed']:,} failed, {counts['unverified']:,} unverified — {display_path(raw)}")
                    result,reason,stats=tolerant_archive(path,record_error,report)
                else:
                    result,reason=tolerant_decode(path,ffprobe,ffmpeg,threads,timeout)
                if not unchanged():
                    result,reason="INCONCLUSIVE","File missing or changed during second pass; run a new strict check"
                    stats=None
                db.execute("DELETE FROM tolerant_archive_members WHERE path=?",(raw,))
                db.execute("DELETE FROM tolerant_archive_stats WHERE path=?",(raw,))
                if stats is not None:
                    db.execute("INSERT INTO tolerant_archive_stats VALUES(?,?,?,?,?,?)",
                        (raw,stats["total"],stats["passed"],stats["failed"],stats["unverified"],stats["structural"]))
                    failures.seek(0)
                    db.executemany("INSERT INTO tolerant_archive_members VALUES(?,?,?,?,?)",
                        ((raw,*json.loads(line)) for line in failures))
                db.execute("INSERT OR REPLACE INTO tolerant_checks VALUES(?,?,?,?,?,?,?,?,?)",
                           (raw,stamp,status,detail,checked,TOLERANT_VERSION,result,reason,now()))
                db.commit()
            done+=1
            counts[result]+=1
            log(f"Second pass {done:,}/{count:,}: {result} — {display_path(raw)}")
            progress(done/max(1,count))
    # Export the separate classifications without rewriting the full inventory.
    filename=os.path.join(store.directory,"full-second-pass.csv")
    with open(filename+".tmp","w",encoding="utf-8",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["path","strict_status","second_pass","second_pass_detail","checked_utc"])
        for raw,status,result,detail,checked in db.execute("SELECT r.path,r.status,t.result,t.detail,t.checked FROM records r JOIN tolerant_checks t ON "+TOLERANT_MATCH+" WHERE r.seen=? ORDER BY r.path",(run,)):
            writer.writerow([display_path(raw),status,result,detail,checked])
    os.replace(filename+".tmp",filename)
    archive_report=os.path.join(store.directory,"full-second-pass-archive-members.csv")
    with open(archive_report+".tmp","w",encoding="utf-8",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["archive_path","member_index","member_name","result","detail"])
        for raw,index,name,status,detail in db.execute("SELECT r.path,m.member_index,m.name,m.result,m.detail FROM records r JOIN tolerant_checks t ON "+TOLERANT_MATCH+" JOIN tolerant_archive_members m ON m.path=t.path WHERE r.seen=? ORDER BY r.path,m.member_index",(run,)):
            writer.writerow([display_path(raw),index,name,status,detail])
    os.replace(archive_report+".tmp",archive_report)
    progress(1)
    return {"checked":done,"results":dict(counts),"report":filename,"archive_report":archive_report}

SORTS = {
    "path":"r.path ASC",
    "path_desc":"r.path DESC",
    "severity":"CASE r.status WHEN 'MISSING' THEN 0 WHEN 'UNREADABLE' THEN 1 "
               "WHEN 'STAT_ERROR' THEN 1 WHEN 'ZERO_BYTES' THEN 2 "
               "WHEN 'DECODE_REVIEW' THEN 3 WHEN 'PROBE_REVIEW' THEN 3 "
               "WHEN 'ARCHIVE_REVIEW' THEN 3 WHEN 'CHANGED' THEN 4 "
               "WHEN 'DECODE_TIMEOUT' THEN 4 WHEN 'UNSUPPORTED_MEDIA' THEN 4 ELSE 5 END, r.path ASC",
    "size":"r.size DESC,r.path ASC",
    "size_asc":"r.size ASC,r.path ASC",
    "checked":"r.checked DESC,r.path ASC",
    "checked_asc":"r.checked ASC,r.path ASC",
    "status":"r.status ASC,r.path ASC",
    "status_desc":"r.status DESC,r.path ASC",
    "stash_id":"COALESCE((SELECT MIN(CAST(l.object_id AS INTEGER)) FROM links l WHERE l.mode=r.mode AND l.run=r.seen AND l.path=r.path),9223372036854775807),r.path ASC",
    "stash_id_desc":"COALESCE((SELECT MAX(CAST(l.object_id AS INTEGER)) FROM links l WHERE l.mode=r.mode AND l.run=r.seen AND l.path=r.path),-1) DESC,r.path ASC",
}

def dvd_group(raw):
    parent=os.path.dirname(raw)
    return parent if os.path.basename(parent).lower()==b"video_ts" and raw.lower().endswith(b".vob") else None

def diagnostic(status, detail, raw):
    if status not in ("DECODE_REVIEW","PROBE_REVIEW"):
        return "other"
    # Only label timestamp-only when the entire saved diagnostic matches the
    # known muxer/repetition messages. The saved log can itself be truncated.
    rest=REPEATED_MESSAGE.sub("",TIMESTAMP_MESSAGE.sub("",detail or "")).strip()
    timing=bool(TIMESTAMP_MESSAGE.search(detail or "")) and not rest
    if dvd_group(raw):
        return "dvd_timestamp" if timing else "dvd_decode"
    return "timestamp" if timing else "decode"

def result_token(mode, raw, stamp, status, detail, checked):
    encoded=json.dumps([mode,raw.hex(),stamp,status,detail,checked],ensure_ascii=True,separators=(",",":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

PREVIEW_LIMIT=8*1024*1024

def desktop_path(path,setting):
    """Optional user-configured container-to-desktop prefix map; never launch paths."""
    candidates=[]
    for entry in str(setting or "").replace("\n",";").split(";"):
        source,sep,destination=entry.partition("=")
        source=source.strip().rstrip("/") or "/"
        destination=destination.strip()
        if sep and source.startswith("/") and destination and inside(path,source):
            candidates.append((source,destination))
    if not candidates: return None
    source,destination=max(candidates,key=lambda pair:len(pair[0]))
    relative=os.path.relpath(path,source)
    if destination.startswith("\\") or re.match(r"^[A-Za-z]:",destination):
        return ntpath.join(destination,*relative.split("/"))
    return os.path.join(destination,relative)

def raster_mime(header):
    if header.startswith(b"\x89PNG\r\n\x1a\n"): return "image/png"
    if header.startswith(b"\xff\xd8\xff"): return "image/jpeg"
    if header[:6] in (b"GIF87a",b"GIF89a"): return "image/gif"
    if header[:4]==b"RIFF" and header[8:12]==b"WEBP": return "image/webp"
    if header.startswith(b"BM"): return "image/bmp"
    return None

def review_media(directory,args,settings):
    """Read only a current flagged file, with version and saved-root checks.
    Never serve arbitrary paths or expose an HTTP filesystem endpoint."""
    mode,key,token=args.get("mode"),args.get("key"),args.get("token")
    include=args.get("include_image",False)
    if mode not in ("full","quick") or type(include) is not bool:
        raise ValueError("Invalid media review request")
    if not isinstance(key,str) or not 2<=len(key)<=16384 or len(key)%2 or not re.fullmatch(r"[0-9a-f]+",key):
        raise ValueError("Invalid file key")
    if not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{64}",token):
        raise ValueError("Invalid result token")
    raw=bytes.fromhex(key)
    db=sqlite3.connect((Path(directory)/"integrity.sqlite3").resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
    try:
        row=db.execute("""SELECT r.stamp,r.status,r.detail,r.checked,r.kind,s.roots
            FROM records r JOIN runs s ON s.mode=r.mode AND s.run=r.seen
            WHERE r.mode=? AND r.path=?""",(mode,raw)).fetchone()
    finally: db.close()
    if not row or row[1] not in FLAG or row[4] not in ("video","image") or token!=result_token(mode,raw,*row[:4]):
        raise ValueError("Finding has changed; refresh results before opening media")
    path=os.fsdecode(raw)
    result={"path":display_path(raw),"desktop_path":desktop_path(path,settings.get("desktopMappings")),"kind":row[4],"available":False}
    roots=[r for r in json.loads(row[5]) if inside(path,r) and path!=r]
    if not roots or not os.path.isabs(path) or os.path.normpath(path)!=path:
        raise ValueError("File is outside the saved scan roots")
    root=max(roots,key=len)
    # Resolve the saved root itself, then open each descendant without following
    # symlinks. O_NONBLOCK prevents a replaced FIFO from hanging the operation.
    fd=None
    try:
        fd=os.open(os.path.realpath(root),os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        parts=os.path.relpath(path,root).split(os.sep)
        for part in parts[:-1]:
            child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
            os.close(fd);fd=child
        child=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
        os.close(fd);fd=child
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or json.dumps([VERSION,*signature(st)])!=row[0]:
            result["message"]="File changed since this check; refresh the integrity result before reviewing."
            return result
        result["available"]=True
        if include and row[4]=="image":
            if st.st_size>PREVIEW_LIMIT:
                result["message"]="Original image exceeds the 8 MiB preview limit. Use desktop fallback."
            else:
                with os.fdopen(os.dup(fd),"rb") as f:
                    data=f.read(PREVIEW_LIMIT+1)
                if len(data)!=st.st_size or signature(os.fstat(fd))!=signature(st):
                    result.update(available=False,message="File changed during preview; recheck it first.")
                else:
                    mime=raster_mime(data[:16])
                    if mime:
                        result.update(mime=mime,base64=base64.b64encode(data).decode("ascii"))
                    else: result["message"]="This image format cannot safely be previewed in the browser. Use desktop fallback."
        return result
    except OSError:
        result["message"]="File unavailable or contains a symbolic link. Use the saved path to investigate."
        return result
    finally:
        if fd is not None: os.close(fd)

def set_review(directory,args):
    """Acknowledge/reopen exactly one current stored finding, never media or tags."""
    mode=args.get("mode")
    key=args.get("key")
    token=args.get("token")
    acknowledged=args.get("acknowledged")
    if mode not in ("full","quick") or type(acknowledged) is not bool:
        raise ValueError("Invalid acknowledgement request")
    if not isinstance(key,str) or not 2<=len(key)<=16384 or len(key)%2 or not re.fullmatch(r"[0-9a-f]+",key):
        raise ValueError("Invalid file key")
    if not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{64}",token):
        raise ValueError("Invalid result token")
    raw=bytes.fromhex(key)
    path=Path(directory)/"integrity.sqlite3"
    if not path.is_file():
        raise ValueError("No results to review")
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=rw",uri=True,timeout=5)
    try:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("""SELECT r.stamp,r.status,r.detail,r.checked FROM records r
                         JOIN runs s ON s.mode=r.mode AND s.run=r.seen
                         WHERE r.mode=? AND r.path=?""",(mode,raw)).fetchone()
        if not row or row[1] not in FLAG or token!=result_token(mode,raw,*row):
            raise ValueError("Finding has changed; refresh results before reviewing")
        db.execute(REVIEW_TABLE)
        if acknowledged:
            db.execute("""INSERT OR REPLACE INTO review_ack
                          (mode,path,stamp,status,detail,checked,acknowledged)
                          VALUES(?,?,?,?,?,?,?)""",(mode,raw,*row,now()))
        else:
            db.execute("DELETE FROM review_ack WHERE mode=? AND path=?",(mode,raw))
        db.commit()
        return {"acknowledged":acknowledged}
    finally:
        db.close()

def review_statuses(value):
    """Optional OR-set of recognised statuses, intersected with the review scope."""
    if not isinstance(value,list) or len(value)>len(GOOD|FLAG) or any(
        not isinstance(item,str) or item not in GOOD|FLAG for item in value):
        raise ValueError("Invalid result status filters")
    return sorted(set(value))

def folder_prefix(key,roots):
    """A byte-exact directory range, never a substring or a filesystem lookup."""
    if not isinstance(key,str) or len(key)>16384 or len(key)%2 or (key and not re.fullmatch(r"[0-9a-f]+",key)):
        raise ValueError("Invalid folder filter")
    if not key: return None
    raw=bytes.fromhex(key)
    if b"\x00" in raw or not raw.startswith(b"/") or os.path.normpath(raw)!=raw:
        raise ValueError("Invalid folder path")
    if not any(raw==os.fsencode(root) or raw.startswith(os.fsencode(root).rstrip(b"/")+b"/") for root in roots):
        raise ValueError("Folder is outside the current scan roots")
    prefix=raw.rstrip(b"/")+b"/"
    # A slash is 0x2f, so the next byte value is the exclusive upper bound.
    return prefix,prefix[:-1]+b"0"

def folder_tree(directory,args):
    """Aggregate one directory level on demand from the current checkpoint.
    Use the existing mode/path index; never enumerate media or materialise a
    whole-library tree. Each response uses one read-only SQLite snapshot."""
    mode=args.get("mode","full")
    key=args.get("folder","")
    page=args.get("page",1)
    expected=args.get("run")
    sort=args.get("sort","name")
    if sort not in ("name","flagged","rate"): raise ValueError("Invalid folder sort")
    if mode not in ("full","quick") or type(page) is not int or not 1<=page<=1000000:
        raise ValueError("Invalid folder tree request")
    limit=100
    empty={"mode":mode,"run":None,"rows":[],"page":1,"has_more":False}
    path=Path(directory)/"integrity.sqlite3"
    if not path.is_file(): return empty
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        run=db.execute("SELECT run,roots FROM runs WHERE mode=?",(mode,)).fetchone()
        if not run: return empty
        run_id,roots=run[0],json.loads(run[1])
        if expected is not None and expected!=run_id:
            raise ValueError("Scan changed; refresh results before browsing folders")
        ack_exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_ack'").fetchone()
        ack="EXISTS(SELECT 1 FROM review_ack a WHERE "+ACK_MATCH+")" if ack_exists else "0"
        # Constants come only from the plugin's status enum, not request data.
        flagged="r.status IN ("+",".join("'"+s+"'" for s in sorted(FLAG))+")"
        aggregate=("COUNT(*),COALESCE(SUM(r.size),0),COALESCE(SUM("+flagged+"),0),"
                   "COALESCE(SUM(CASE WHEN "+flagged+" THEN CASE WHEN "+ack+" THEN 1 ELSE 0 END ELSE 0 END),0)")
        source=" FROM records r INDEXED BY sqlite_autoindex_records_1 WHERE r.mode=? AND r.seen=? AND r.path>=? AND r.path<?"
        def node(raw,name,values):
            count,size,flags,reviewed,has_children=values
            return {"key":raw.hex(),"path":display_path(raw),"name":display_path(name),
                    "files":count,"size_bytes":size,"flagged":flags,"reviewed":reviewed,"pending":flags-reviewed,
                    "has_children":bool(has_children)}
        if not key:
            rows=[]
            for root in roots:
                raw=os.fsencode(root)
                low,high=folder_prefix(raw.hex(),roots)
                rest="substr(r.path,"+str(len(low)+1)+")"
                values=db.execute("SELECT "+aggregate+",COALESCE(MAX(instr("+rest+",x'2f')>0),0)"+source,(mode,run_id,low,high)).fetchone()
                rows.append(node(raw,raw,values))
            if sort=="flagged": rows.sort(key=lambda row:(-row["flagged"],row["key"]))
            elif sort=="rate": rows.sort(key=lambda row:(-row["flagged"]/max(1,row["files"]),row["key"]))
            return {"mode":mode,"run":run_id,"rows":rows,"page":1,"has_more":False}
        low,high=folder_prefix(key,roots)
        rest="substr(r.path,"+str(len(low)+1)+")"
        slash="instr("+rest+",x'2f')"
        child="substr("+rest+",1,"+slash+"-1)"
        deeper="instr(substr("+rest+","+slash+"+1),x'2f')>0"
        order={"name":"child","flagged":"4 DESC,child","rate":"1.0*SUM("+flagged+")/COUNT(*) DESC,child"}[sort]
        sql=("SELECT "+child+" AS child,"+aggregate+",MAX("+deeper+")"+source+
             " AND "+slash+">0 GROUP BY child ORDER BY "+order+" LIMIT ? OFFSET ?")
        rows=db.execute(sql,(mode,run_id,low,high,limit+1,(page-1)*limit)).fetchall()
        return {"mode":mode,"run":run_id,"rows":[node(low+name,name,values) for name,*values in rows[:limit]],
                "page":page,"has_more":len(rows)>limit}
    finally:
        db.close()

def bulk_review(directory,args):
    mode=args.get("mode")
    acknowledged=args.get("acknowledged")
    action=args.get("action")
    if mode not in ("full","quick") or type(acknowledged) is not bool:
        raise ValueError("Invalid bulk acknowledgement request")
    path=Path(directory)/"integrity.sqlite3"
    if not path.is_file(): raise ValueError("No results to review")
    items=args.get("items")
    if action=="set_reviews":
        if not isinstance(items,list) or not 1<=len(items)<=250:
            raise ValueError("Select between 1 and 250 findings per request")
        keys={}
        for item in items:
            if not isinstance(item,dict): raise ValueError("Invalid selection")
            key,token=item.get("key"),item.get("token")
            if not isinstance(key,str) or not 2<=len(key)<=16384 or len(key)%2 or not re.fullmatch(r"[0-9a-f]+",key):
                raise ValueError("Invalid file key")
            if not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{64}",token):
                raise ValueError("Invalid result token")
            keys[bytes.fromhex(key)]=token
    else:
        search=args.get("search","")
        statuses=review_statuses(args.get("statuses",[]))
        folder=args.get("folder","")
        expected=args.get("expected")
        run=args.get("run")
        if not isinstance(search,str) or len(search)>256 or type(expected) is not int or not 1<=expected<=10000 or not isinstance(run,str):
            raise ValueError("Bulk filter requires 1–10,000 current matching findings and a current run")
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=rw",uri=True,timeout=5)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute(REVIEW_TABLE)
        current=db.execute("SELECT run,roots FROM runs WHERE mode=?",(mode,)).fetchone()
        if not current: raise ValueError("No current results")
        current,roots=current[0],json.loads(current[1])
        rows=[]
        stale=0
        if action=="set_reviews":
            for raw,token in keys.items():
                row=db.execute("SELECT stamp,status,detail,checked FROM records WHERE mode=? AND seen=? AND path=?",(mode,current,raw)).fetchone()
                if not row or row[1] not in FLAG or result_token(mode,raw,*row)!=token:
                    stale+=1;continue
                rows.append((raw,*row))
        else:
            if run!=current: raise ValueError("Scan changed; refresh results before bulk review")
            flags=sorted(FLAG)
            ack="EXISTS(SELECT 1 FROM review_ack a WHERE "+ACK_MATCH+")"
            sql="SELECT r.path,r.stamp,r.status,r.detail,r.checked FROM records r WHERE r.mode=? AND r.seen=? AND r.status IN ("+",".join("?" for _ in flags)+") AND "+("NOT " if acknowledged else "")+ack
            params=[mode,current,*flags]
            if statuses:
                sql+=" AND r.status IN ("+",".join("?" for _ in statuses)+")"
                params.extend(statuses)
            bounds=folder_prefix(folder,roots)
            if bounds:
                sql+=" AND r.path>=? AND r.path<?"
                params.extend(bounds)
            if search:
                sql+=" AND instr(lower(CAST(r.path AS TEXT)),lower(?))>0"
                params.append(search)
            rows=db.execute(sql+" LIMIT 10001",params).fetchall()
            if len(rows)!=expected:
                raise ValueError("Matching findings changed; refresh results and confirm the new count")
        if acknowledged:
            ts=now()
            db.executemany("INSERT OR REPLACE INTO review_ack VALUES(?,?,?,?,?,?,?)",[(mode,*row,ts) for row in rows])
        else:
            db.executemany("DELETE FROM review_ack WHERE mode=? AND path=?",[(mode,row[0]) for row in rows])
        db.commit()
        return {"acknowledged":acknowledged,"changed":len(rows),"stale":stale}
    finally:
        db.close()


def archive_findings(directory,args):
    key,token,page=args.get("key"),args.get("token"),args.get("page",1)
    if not isinstance(key,str) or not 2<=len(key)<=16384 or len(key)%2 or not re.fullmatch(r"[0-9a-f]+",key):
        raise ValueError("Invalid archive key")
    if not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{64}",token) or type(page) is not int or not 1<=page<=1000000:
        raise ValueError("Invalid archive findings request")
    raw=bytes.fromhex(key)
    db=sqlite3.connect((Path(directory)/"integrity.sqlite3").resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
    try:
        db.execute("BEGIN")
        tables={name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"tolerant_checks","tolerant_archive_members","tolerant_archive_stats"}<=tables:
            raise ValueError("No archive second-pass results available")
        finding=db.execute("SELECT r.stamp,r.status,r.detail,r.checked FROM records r JOIN runs s ON s.mode=r.mode AND s.run=r.seen JOIN tolerant_checks t ON "+TOLERANT_MATCH+" WHERE r.path=? AND r.kind='archive'",(raw,)).fetchone()
        if not finding or token!=result_token("full",raw,*finding):
            raise ValueError("Archive finding changed; refresh results first")
        rows=db.execute("SELECT member_index,name,result,detail FROM tolerant_archive_members WHERE path=? ORDER BY member_index LIMIT 101 OFFSET ?",(raw,(page-1)*100)).fetchall()
        return {"rows":[dict(zip(("index","name","result","detail"),row)) for row in rows[:100]],"page":page,"has_more":len(rows)>100}
    finally:
        db.close()

def review_results(directory, args):
    """Read a bounded page of current checkpoints, even during a scan."""
    mode=args.get("mode","full")
    selection=args.get("filter","review")
    statuses=review_statuses(args.get("statuses",[]))
    hide_reviewed=args.get("hide_reviewed",False)
    if type(hide_reviewed) is not bool: raise ValueError("Invalid hide-reviewed filter")
    search=args.get("search","")
    page=args.get("page",1)
    sort=args.get("sort","path")
    group=args.get("group","")
    folder=args.get("folder","")
    stash_status=args.get("stash_status","any")
    stash_id=args.get("stash_id","")
    file_kind=args.get("file_kind","any")
    checked_from=args.get("checked_from","")
    checked_to=args.get("checked_to","")
    if not isinstance(stash_status,str) or stash_status not in ("any","found","not_indexed","unknown","missing"):
        raise ValueError("Invalid Stash index status")
    if not isinstance(stash_id,str) or (stash_id and not re.fullmatch(r"[0-9]{1,19}",stash_id)):
        raise ValueError("Stash ID must be numeric")
    if not isinstance(file_kind,str) or file_kind not in ("any",*FILE_KINDS):
        raise ValueError("Invalid file type")
    def check_date(value):
        if not isinstance(value,str) or (value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}",value)):
            raise ValueError("Last checked dates must be YYYY-MM-DD")
        if value: return dt.date.fromisoformat(value)
    date_from,date_to=check_date(checked_from),check_date(checked_to)
    if date_from and date_to and date_from>date_to:
        raise ValueError("Last checked start date must not follow end date")
    if mode not in ("full","quick"):
        raise ValueError("Invalid review mode")
    if not isinstance(selection,str) or selection not in GOOD | FLAG | {"all","review","flagged","reviewed","unindexed","dvd","timestamp","priority","tolerant_complete","tolerant_failed","tolerant_inconclusive","tolerant_pending","torrent"}:
        raise ValueError("Invalid review filter")
    if not isinstance(sort,str) or sort not in SORTS:
        raise ValueError("Invalid review sort")
    if not isinstance(search,str) or len(search)>256:
        raise ValueError("Path search must be at most 256 characters")
    if not isinstance(group,str) or len(group)>16384 or (group and (len(group)%2 or not re.fullmatch(r"[0-9a-f]+",group))):
        raise ValueError("Invalid DVD group")
    if type(page) is not int or not 1<=page<=1000000:
        raise ValueError("Invalid review page")
    limit=args.get("page_size",50)
    if type(limit) is not int or limit not in (25,50,100,250,500): raise ValueError("Invalid page size")
    path=Path(directory)/"integrity.sqlite3"
    empty={"mode":mode,"scan":None,"rows":[],"matching":0,"page":1,"page_size":limit,"dvd_groups":[]}
    if not path.is_file():
        return empty
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
    try:
        db.execute("PRAGMA query_only=ON")
        db.create_function("dvd_group",1,dvd_group,deterministic=True)
        db.create_function("diagnostic",3,diagnostic,deterministic=True)
        db.execute("BEGIN")
        run=db.execute("SELECT run,roots,started,completed,walk_errors,index_complete,skipped,checked,reused FROM runs WHERE mode=?",(mode,)).fetchone()
        if not run:
            return empty
        run_id,roots,started,complete,errors,index_complete,skipped,checked,reused=run
        scope=run_index_mode(db,mode,run_id)
        index_coverage=bool(index_complete and scope in ("full","archive"))
        base="r.mode=? AND r.seen=?"
        params=[mode,run_id]
        grouped=db.execute("SELECT r.status,COUNT(*),COALESCE(SUM(r.size),0) FROM records r WHERE "+base+" GROUP BY r.status",params).fetchall()
        counts={status:count for status,count,_ in grouped}
        linked="EXISTS(SELECT 1 FROM links l WHERE l.mode=r.mode AND l.run=r.seen AND l.path=r.path)"
        unindexed="r.kind IN ('image','video') AND NOT "+linked
        missing_links=None
        if index_coverage:
            missing_links=db.execute("SELECT COUNT(*) FROM records r WHERE "+base+" AND "+unindexed,params).fetchone()[0]
        ack_exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_ack'").fetchone()
        ack="EXISTS(SELECT 1 FROM review_ack a WHERE "+ACK_MATCH+")" if ack_exists else "0"
        flag_sql="r.status IN ("+",".join("?" for _ in FLAG)+")"
        flags=sorted(FLAG)
        flagged=sum(counts.get(status,0) for status in FLAG)
        reviewed=db.execute("SELECT COUNT(*) FROM records r WHERE "+base+" AND "+flag_sql+" AND "+ack,[*params,*flags]).fetchone()[0] if ack_exists else 0
        tol_exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tolerant_checks'").fetchone()
        archive_stats_exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tolerant_archive_stats'").fetchone()
        tol="(SELECT t.result FROM tolerant_checks t WHERE "+TOLERANT_MATCH+")" if tol_exists and mode=="full" else "NULL"
        tol_counts={}
        completed_unreviewed=0
        if mode=="full":
            for result,n,unreviewed in db.execute("SELECT "+tol+",COUNT(*),SUM(CASE WHEN "+ack+" THEN 0 ELSE 1 END) FROM records r WHERE "+base+" AND "+TOLERANT_ELIGIBLE+" GROUP BY 1",params):
                tol_counts[result or "PENDING"]=n
                if result=="COMPLETE": completed_unreviewed=unreviewed
        dvd_sql="r.status IN ('PROBE_REVIEW','DECODE_REVIEW') AND dvd_group(r.path) IS NOT NULL"
        groups=db.execute("SELECT dvd_group(r.path),COUNT(*),SUM(CASE WHEN "+ack+" THEN 0 ELSE 1 END) FROM records r WHERE "+base+" AND "+dvd_sql+" GROUP BY dvd_group(r.path) ORDER BY dvd_group(r.path) LIMIT 101",params).fetchall()
        dvd_count=db.execute("SELECT COUNT(*) FROM records r WHERE "+base+" AND "+dvd_sql,params).fetchone()[0]
        scan={"run":run_id,"started":started,"roots":json.loads(roots),"complete":bool(complete),
              "walk_errors":errors,"index_complete":bool(index_complete),"index_mode":scope,"index_coverage":index_coverage,"skipped":skipped,
              "checked":checked,"reused":reused,"files":sum(counts.values()),
              "size_bytes":sum(size for _,_,size in grouped),"flagged":flagged,
              "reviewed":reviewed,"pending_review":flagged-reviewed,"priority_review":flagged-reviewed-completed_unreviewed,"tolerant_counts":tol_counts,"dvd_flagged":dvd_count,
              "unindexed_media":missing_links,"counts":counts}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_progress'").fetchone():
            snapshot=db.execute("SELECT state FROM scan_progress WHERE mode=? AND run=?",(mode,run_id)).fetchone()
            if snapshot:
                metadata=json.loads(snapshot[0])
                for field in ("inventory_reused","index_reused","inventory_at","index_at"):
                    scan[field]=metadata.get(field)
        where=base
        if selection in ("review","flagged","reviewed"):
            where+=" AND "+flag_sql
            params.extend(flags)
            if selection=="review":
                where+=" AND NOT "+ack
            elif selection=="reviewed":
                where+=" AND "+ack
        elif selection=="priority":
            where+=" AND "+flag_sql+" AND NOT "+ack+" AND COALESCE("+tol+",'')!='COMPLETE'"
            params.extend(flags)
        elif selection.startswith("tolerant_"):
            where+=" AND "+TOLERANT_ELIGIBLE+" AND COALESCE("+tol+",'PENDING')=?"
            params.append(selection.split("_",1)[1].upper())
        elif selection=="torrent":
            where+=" AND r.status IN ('TORRENT_EMPTY','TORRENT_PARTIAL')"
        elif selection=="unindexed":
            where+=" AND "+(unindexed if index_coverage else "0")
        elif selection=="dvd":
            where+=" AND "+dvd_sql
        elif selection=="timestamp":
            where+=" AND r.status IN ('DECODE_REVIEW','PROBE_REVIEW') AND diagnostic(r.status,r.detail,r.path) IN ('timestamp','dvd_timestamp')"
        elif selection!="all":
            where+=" AND r.status=?"
            params.append(selection)
        if statuses:
            where+=" AND r.status IN ("+",".join("?" for _ in statuses)+")"
            params.extend(statuses)
        if hide_reviewed:
            where+=" AND NOT "+ack
        bounds=folder_prefix(folder,json.loads(roots))
        if bounds:
            where+=" AND r.path>=? AND r.path<?"
            params.extend(bounds)
        if group:
            where+=" AND "+dvd_sql+" AND dvd_group(r.path)=?"
            params.append(bytes.fromhex(group))
        if search:
            where+=" AND instr(lower(CAST(r.path AS TEXT)),lower(?))>0"
            params.append(search)
        if stash_status=="found":
            where+=" AND "+linked+" AND r.status!='MISSING'"
        elif stash_status=="missing":
            where+=" AND "+linked+" AND r.status='MISSING'"
        elif stash_status=="not_indexed":
            where+=" AND "+("NOT "+linked if index_coverage else "0")
        elif stash_status=="unknown":
            where+=" AND "+("0" if index_coverage else "NOT "+linked)
        if stash_id:
            where+=" AND EXISTS(SELECT 1 FROM links l WHERE l.mode=r.mode AND l.run=r.seen AND l.path=r.path AND l.object_id=?)"
            params.append(stash_id)
        if file_kind!="any":
            where+=" AND r.kind=?"
            params.append(file_kind)
        if date_from:
            where+=" AND r.checked>=?"
            params.append(date_from.isoformat())
        if date_to:
            where+=" AND substr(r.checked,1,10)<=?"
            params.append(date_to.isoformat())
        matching=db.execute("SELECT COUNT(*) FROM records r WHERE "+where,params).fetchone()[0]
        page=min(page,max(1,(matching+limit-1)//limit))
        rows=[]
        query=("SELECT r.path,r.size,r.kind,r.status,r.detail,r.checked,r.stamp,"+linked+","+ack+
               " FROM records r WHERE "+where+" ORDER BY "+SORTS[sort]+" LIMIT ? OFFSET ?")
        for raw,size,kind,status,detail,checked,stamp,indexed,acknowledged in db.execute(query,[*params,limit,(page-1)*limit]):
            links=[{"kind":k,"id":oid} for k,oid in db.execute(
                "SELECT kind,object_id FROM links WHERE mode=? AND run=? AND path=? ORDER BY kind,object_id LIMIT 5",
                (mode,run_id,raw))]
            folder=dvd_group(raw) if status in ("PROBE_REVIEW","DECODE_REVIEW") else None
            second=None
            if tol_exists and mode=="full":
                second=db.execute("SELECT t.result,t.detail,t.checked FROM tolerant_checks t WHERE t.path=? AND t.stamp=? AND t.strict_status=? AND t.strict_detail=? AND t.strict_checked=? AND t.version=?", (raw,stamp,status,detail,checked,TOLERANT_VERSION)).fetchone()
            second_info=dict(zip(("result","detail","checked"),second)) if second else None
            if second_info and kind=="archive" and archive_stats_exists:
                stats=db.execute("SELECT total,passed,failed,unverified,structural FROM tolerant_archive_stats WHERE path=?",(raw,)).fetchone()
                if stats: second_info["archive"]=dict(zip(("total","passed","failed","unverified","structural"),stats))
            rows.append({"path":display_path(raw),"size_bytes":size,"kind":kind,
                         "status":status,"detail":detail,"checked":checked,
                         "diagnostic":diagnostic(status,detail,raw),"second_pass":second_info,
                         "dvd_group":display_path(folder) if folder else None,
                         "reviewed":bool(acknowledged),"reviewable":status in FLAG,
                         "key":raw.hex(),"token":result_token(mode,raw,stamp,status,detail,checked),
                         "indexed":"yes" if indexed else "no" if index_absence_known(scope,index_complete,kind) else "unknown",
                         "links":links})
        return {"mode":mode,"scan":scan,"rows":rows,"matching":matching,"page":page,"page_size":limit,
                "dvd_groups":[{"key":raw.hex(),"path":display_path(raw),"count":count,"pending":pending} for raw,count,pending in groups[:100]],
                "dvd_groups_truncated":len(groups)>100}
    finally:
        db.close()


def reclassify_markers(store,patterns):
    changed=0
    for mode in ("quick","full"):
        # Only reinterpret previously recorded empty/readable files. Keep
        # genuine accessibility errors, missing paths and changed files flagged.
        rows=store.db.execute("""SELECT path,status,size FROM records
            WHERE mode=? AND kind='other' AND (
              (size=0 AND status IN ('ZERO_BYTES','IGNORED_MARKER')) OR
              (size>0 AND status='READ_OK_UNVERIFIED' AND substr(path,-4) IN (?,?,?,?)))""",
            (mode,b".!qb",b".!qB",b".!Qb",b".!QB")).fetchall()
        for raw,status,size in rows:
            target=torrent_placeholder(raw,"other",size)
            if target:
                detail=TORRENT_DETAILS[target]
            elif ignored_marker(raw,"other",size,patterns):
                target,detail="IGNORED_MARKER","Expected empty non-media marker; not content-validated"
            else:
                target,detail="ZERO_BYTES","Empty regular file"
            if target!=status:
                store.db.execute("UPDATE records SET status=?,detail=? WHERE mode=? AND path=?",(target,detail,mode,raw))
                changed+=1
        store.db.commit()
        # Refresh the saved flag count for completed/stopped checkpoints.
        run=store.run_id(mode)
        if run:
            row=store.db.execute("SELECT state FROM scan_progress WHERE mode=? AND run=?",(mode,run)).fetchone()
            if row:
                state=json.loads(row[0])
                state["flagged"]=store.db.execute("SELECT COUNT(*) FROM records WHERE mode=? AND seen=? AND status IN ("+",".join("?" for _ in FLAG)+")",(mode,run,*FLAG)).fetchone()[0]
                store.db.execute("UPDATE scan_progress SET state=? WHERE mode=? AND run=?",(json.dumps(state),mode,run))
                store.db.commit()
            store.export(mode)
    return {"reclassified":changed}


def media_worker(payload):
    path,kind,mode,ffprobe,ffmpeg,threads,timeout,gpu,devices,patterns=payload["args"]
    st=os.lstat(path)
    if not stat.S_ISREG(st.st_mode) or tuple(payload["signature"])!=signature(st):
        return "CHANGED","File changed before worker started"
    reporter=WorkerProgress(*payload["telemetry"],st.st_size,kind) if payload.get("telemetry") else None
    return inspect(path,st,kind,mode,ffprobe,ffmpeg,threads,timeout,gpu,devices,patterns,reporter)


# The launcher holds the same global flock as a native integrity task.
# Transfer the locked open-file description to the detached child; no PID
# file is ever used as the exclusive ownership primitive.
BACKGROUND_ACTIONS={"full","quick","retry","fresh",*RESUME_ACTIONS,"continue_full","continue_quick"}


def background_path(directory):
    return os.path.join(directory,"background.json")


def write_background(directory,state):
    fd,path=tempfile.mkstemp(prefix=".background-",dir=directory)
    try:
        with os.fdopen(fd,"w") as f:
            json.dump(state,f)
        os.replace(path,background_path(directory))
    finally:
        if os.path.exists(path): os.unlink(path)


def proc_identity(pid):
    try:
        fields=Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")",1)[1].split()
        if fields[0]=="Z": return None
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()+":"+fields[19]
    except (OSError,ValueError,IndexError,TypeError):
        return None


def background_status(directory):
    try:
        with open(background_path(directory)) as f: state=json.load(f)
    except (OSError,ValueError): return {}
    # PID reuse cannot turn a stale record into a live runner.
    identity=state.get("identity")
    active=bool(identity and identity==proc_identity(state.get("pid",0)) and state.get("phase") in ("running","starting"))
    return {**state,"active":active,"phase":"interrupted" if not active and state.get("phase") in ("running","starting") else state.get("phase")}


def launch_background(payload,directory):
    args=dict(payload.get("args") or {})
    action=args.get("scan_action")
    if action not in BACKGROUND_ACTIONS: raise ValueError("Unsupported background check")
    args["action"]=action
    args.pop("scan_action",None)
    # Fetch the configured key while the current interactive session is valid.
    # Only the process stdin carries credentials; no file or argv stores them.
    api=Stash(payload["server_connection"]).index_client()
    conn=api.connection
    os.makedirs(directory,mode=0o700,exist_ok=True)
    with open(os.path.join(directory,"scan.lock"),"a") as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: raise RuntimeError("Another integrity task is running") from None
        # Validate the continuation before spawning so an incompatible
        # checkpoint is rejected synchronously, without changing results.
        if action.startswith("continue_"):
            mode=action.rsplit("_",1)[1]
            db=sqlite3.connect(os.path.join(directory,"integrity.sqlite3"))
            try:
                row=db.execute("SELECT roots FROM runs WHERE mode=?",(mode,)).fetchone()
                if not row: raise ValueError("No saved scan to continue")
                roots=normalize_roots(json.loads(row[0]),directory)
                holder=type("Checkpoint",(),{"db":db})()
                continuation_checkpoint(holder,mode,roots)
            finally: db.close()
        fd=lock.fileno()
        log_path=os.path.join(directory,"background.log")
        # One bounded-by-run log, private to Stash, never a credential store.
        with open(log_path,"w") as log_file:
            proc=subprocess.Popen([sys.executable,os.path.abspath(__file__),"--background",str(fd)],
                stdin=subprocess.PIPE,stdout=log_file,stderr=log_file,start_new_session=True,pass_fds=(fd,))
        try:
            state=dict(pid=proc.pid,identity=proc_identity(proc.pid),phase="starting",action=action,started=time.time())
            write_background(directory,state)
            proc.stdin.write(json.dumps({"args":args,"server_connection":conn}).encode())
            proc.stdin.close()
        except BaseException:
            proc.terminate();proc.wait()
            raise
        return {"background":True,"action":action,"pid":proc.pid}


def control_background(directory,action):
    state=background_status(directory)
    if not state.get("active") or state.get("phase")!="running": raise ValueError("No controllable background check is running")
    if not hasattr(os,"pidfd_open") or not hasattr(signal,"pidfd_send_signal"):
        raise RuntimeError("Safe background signalling requires Linux pidfd support")
    fd=os.pidfd_open(state["pid"])
    try:
        if proc_identity(state["pid"])!=state["identity"]:
            raise ValueError("Background process has already exited")
        signal.pidfd_send_signal(fd,signal.SIGUSR1 if action=="pause_background" else signal.SIGTERM)
    finally: os.close(fd)
    return {"requested":action,"pid":state["pid"]}


def background_main(payload,fd):
    directory=os.path.join(payload["server_connection"].get("Dir") or "/config","media-integrity")
    state=background_status(directory)
    state.pop("active",None)
    state["phase"]="running"
    write_background(directory,state)
    try:
        main(payload,inherited_lock=os.dup(fd),background=True)
        state.update(phase="finished")
    except PauseRequested:
        state.update(phase="paused")
    except KeyboardInterrupt:
        state.update(phase="interrupted")
    except Exception as exc:
        state.update(phase="failed",error=clean(exc))
        log("Background check failed: "+clean(exc),"e")
    finally:
        state["finished"]=time.time()
        write_background(directory,state)
        os.close(fd)


def main(payload,inherited_lock=None,background=False):
    args=payload.get("args") or {}
    action=args.get("action","full")
    if action not in {"start_background","pause_background","stop_background","continue_full","continue_quick","full","quick","retry","fresh","tags","export","review","set_review","set_reviews","set_matching_reviews","progress","reclassify_markers","tolerant_review","review_media","folders","archive_findings","resume_index_full","resume_index_quick","restart_index_full","restart_index_quick","file_types"} | set(RESUME_ACTIONS):
        raise ValueError("Unknown task action")
    conn=payload["server_connection"]
    config_dir=conn.get("Dir") or "/config"
    state_dir=os.path.join(config_dir,"media-integrity")
    if not os.path.isabs(state_dir):
        raise ValueError("Stash configuration directory must be absolute")
    if action=="start_background":
        return launch_background(payload,state_dir)
    if action in ("pause_background","stop_background"):
        return control_background(state_dir,action)
    if action=="progress":
        return scan_progress_results(state_dir)
    if action=="file_types":
        return file_type_breakdown(state_dir,args)
    if action=="review":
        return review_results(state_dir,args)
    if action=="folders":
        return folder_tree(state_dir,args)
    if action=="archive_findings":
        return archive_findings(state_dir,args)
    if action=="set_review":
        return set_review(state_dir,args)
    if action in ("set_reviews","set_matching_reviews"):
        return bulk_review(state_dir,args)
    api=Stash(conn)
    if action in ("resume_index_full","resume_index_quick","restart_index_full","restart_index_quick"):
        store=Store(state_dir)
        try: return index_only(store,api.index_client(),action.rsplit("_",1)[1],restart=action.startswith("restart"))
        finally: store.close()
    general,settings=api.config()
    if action=="review_media":
        return review_media(state_dir,args,settings)
    store=Store(state_dir,inherited_lock=inherited_lock)
    try:
        continuing=action in ("continue_full","continue_quick")
        if continuing:
            mode=action.rsplit("_",1)[1]
            row=store.db.execute("SELECT roots FROM runs WHERE mode=?",(mode,)).fetchone()
            if not row: raise ValueError("No saved scan to continue")
            saved_roots=normalize_roots(json.loads(row[0]),state_dir)
            saved=continuation_checkpoint(store,mode,saved_roots)
            requested=set(saved.get("video_requested",["cpu"]))
            gpu_mode=next((key for key,slots in VIDEO_MODES.items() if set(slots)==requested),"cpu")
            args={**args,"gpu_mode":gpu_mode,"index_mode":saved.get("index_mode","full"),"archive_worker":bool(saved.get("archive_worker")),"intel_backend":saved.get("intel_backend","vaapi"),"resident":bool(saved.get("resident"))}
            action="quick" if mode=="quick" else "full"
        patterns=marker_patterns(settings.get("ignoreMarkers"))
        if action=="reclassify_markers":
            return reclassify_markers(store,patterns)
        if action=="export":
            return {"reports":[store.export(m) for m in ("full","quick")]}
        if action=="tags":
            return apply_tags(store,api,bool(settings.get("tagPassed",False)))
        if action=="tolerant_review":
            threads=max(1,min(16,int(settings.get("threads") or 2)))
            timeout=float(settings.get("timeoutHours") or 0)*3600
            if not math.isfinite(timeout) or timeout<0:
                raise ValueError("Invalid decoder timeout")
            return run_tolerant_review(store,binary(general.get("ffprobePath"),"ffprobe"),binary(general.get("ffmpegPath"),"ffmpeg"),threads,timeout)
        configured=(settings.get("roots") or "").strip()
        roots=saved_roots if continuing else normalize_roots([p.strip() for p in configured.replace("\n",";").split(";") if p.strip()]
             if configured else [x["path"] for x in general.get("stashes",[])], state_dir)
        threads=max(1,min(16,int(settings.get("threads") or 2)))
        timeout=float(settings.get("timeoutHours") or 0)*3600
        if not math.isfinite(timeout) or timeout<0:
            raise ValueError("Invalid decoder timeout")
        ffprobe=ffmpeg=None
        if RESUME_ACTIONS.get(action,("quick" if action=="quick" else "full",False,False))[0]!="quick":
            ffprobe=binary(general.get("ffprobePath"),"ffprobe")
            ffmpeg=binary(general.get("ffmpegPath"),"ffmpeg")
        gpu_mode=args.get("gpu_mode","cpu")
        if not isinstance(gpu_mode,str) or gpu_mode not in VIDEO_MODES:
            raise ValueError("Invalid decoder selection")
        devices={"intel":str(settings.get("intelDevice") or "/dev/dri/renderD128"),
                 "nvidia":str(settings.get("nvidiaDevice") or "0")}
        intel_backend=args.get("intel_backend","vaapi")
        if intel_backend not in ("vaapi","qsv"):
            raise ValueError("Invalid Intel backend")
        resident=args.get("resident",False)
        if not isinstance(resident,bool):
            raise ValueError("Resident decode selection must be boolean")
        devices.update(intel_backend=intel_backend,resident=resident)
        selected=VIDEO_MODES[gpu_mode] if ffmpeg else ()
        requested=tuple(slot for slot in selected if slot!="cpu")
        gpus=[]
        for gpu in requested:
            ok,detail=gpu_available(ffmpeg,gpu,devices[gpu],intel_backend)
            if ok:
                gpus.append(gpu);log("Hardware decoder available: "+gpu)
            else:
                log("Selected GPU unavailable, using remaining selected devices or software: "+gpu+" — "+detail,"w")
        archive_worker=args.get("archive_worker",False)
        if not isinstance(archive_worker,bool):
            raise ValueError("Archive worker selection must be boolean")
        index_mode=args.get("index_mode","full")
        if index_mode not in INDEX_MODES:
            raise ValueError("Invalid Stash cross-check mode")
        skip_index=RESUME_ACTIONS.get(action,("full",False,False))[2]
        index_api=api.index_client() if index_mode!="none" and (continuing or not skip_index) else api
        result=scan(store,roots,index_api,action,ffprobe,ffmpeg,threads,timeout,parallel=not bool(settings.get("sequentialIndex",False)),gpus=tuple(gpus),devices=devices,patterns=patterns,requested=requested,index_mode=index_mode,cpu_video="cpu" in selected,archive_worker=archive_worker,continuing=continuing,background=background)
        if not background and not continuing and index_mode=="full" and action not in RESUME_ACTIONS and action!="quick" and settings.get("tagAfterScan") and result and result["complete"] and result["index_complete"]:
            result.update(apply_tags(store,api,bool(settings.get("tagPassed",False))))
        progress(1)
        return result
    finally:
        store.close()

if __name__=="__main__":
    os.umask(0o077)
    def interrupted(sig, frame):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupted)
    if len(sys.argv)==3 and sys.argv[1]=="--background":
        def stop_once(sig,frame):
            # A second click or repeated signal must not interrupt cleanup.
            signal.signal(signal.SIGUSR1,signal.SIG_IGN)
            signal.signal(signal.SIGTERM,signal.SIG_IGN)
            if sig==signal.SIGUSR1: raise PauseRequested()
            raise KeyboardInterrupt()
        signal.signal(signal.SIGUSR1,stop_once)
        signal.signal(signal.SIGTERM,stop_once)
        background_main(json.load(sys.stdin),int(sys.argv[2]))
        sys.exit(0)
    if sys.argv[1:]==["--media-worker"]:
        try:
            print(json.dumps(media_worker(json.load(sys.stdin)),ensure_ascii=True),flush=True)
        except (FileNotFoundError,PermissionError) as exc:
            print(json.dumps(["CHANGED",clean(exc)]),flush=True)
        except BaseException as exc:
            log("Media worker failed: "+clean(exc),"w")
            sys.exit(1)
        sys.exit(0)
    if sys.argv[1:]==["--index-worker"]:
        try:
            sys.exit(0 if index_worker_main(json.load(sys.stdin)) else 1)
        except KeyboardInterrupt:
            sys.exit(130)
        except Exception as exc:
            log("Index worker failed: "+clean(exc),"w")
            sys.exit(1)
    try:
        output=main(json.load(sys.stdin))
        print(json.dumps({"output":output},ensure_ascii=True),flush=True)
    except KeyboardInterrupt:
        print(json.dumps({"error":"Scan stopped; completed files remain checkpointed"}),flush=True)
    except Exception as exc:
        message=clean(exc)
        log(message,"e")
        print(json.dumps({"error":message}),flush=True)
