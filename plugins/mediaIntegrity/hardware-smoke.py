#!/usr/bin/env python3
"""Optional local hardware smoke test: synthetic fixtures only, no Stash DB."""
import json
import tempfile
import time
import subprocess
from pathlib import Path
import mediaIntegrity as mi

def main():
    ffmpeg=mi.binary(None,"ffmpeg")
    ffprobe=mi.binary(None,"ffprobe")
    with tempfile.TemporaryDirectory(prefix="integrity-hw-smoke-") as folder:
        root=Path(folder)
        good=root/"good.mp4"
        subprocess.run([ffmpeg,"-nostdin","-hide_banner","-loglevel","error","-f","lavfi","-i",
            "testsrc2=size=640x360:rate=30","-t","8","-c:v","libx264","-pix_fmt","yuv420p",
            "-g","30","-movflags","+faststart",str(good)],check=True)
        packets=json.loads(subprocess.check_output([ffprobe,"-v","error","-select_streams","v:0",
            "-show_packets","-show_entries","packet=pos,size","-of","json",str(good)]))["packets"]
        data=good.read_bytes()
        packet=packets[len(packets)//2]
        pos=int(packet["pos"])
        if int(packet["size"])<8:
            raise RuntimeError("Unexpected synthetic packet size")
        damaged=root/"damaged-packet.mp4"
        damaged.write_bytes(data[:pos]+b"\xff\xff\xff\xff"+data[pos+4:])
        short=root/"truncated.mp4"
        short.write_bytes(data[:len(data)//2])
        devices={"intel":"/dev/dri/renderD128","nvidia":"0"}
        cases=[(None,"CPU",devices)]
        for gpu,backend in (("intel","vaapi"),("intel","qsv"),("nvidia","vaapi")):
            ok,detail=mi.gpu_available(ffmpeg,gpu,devices[gpu],backend)
            name="Intel "+backend.upper() if gpu=="intel" else "NVIDIA NVDEC"
            if not ok:
                print(name,"unavailable:",detail,flush=True)
                continue
            for resident in (False,True):
                cases.append((gpu,name+(" resident" if resident else " download"),
                              {**devices,"intel_backend":backend,"resident":resident}))
        issues=0
        for gpu,name,config in cases:
            print("\n===",name,"===",flush=True)
            for path in (good,damaged,short):
                start=time.monotonic()
                status,detail=mi.media_check(str(path),"video",ffprobe,ffmpeg,2,60,gpu,config)
                elapsed=time.monotonic()-start
                expect_pass=path==good
                actual_pass=status in mi.GOOD
                correct=actual_pass==expect_pass
                # A valid clip must actually exercise the selected path.
                if expect_pass and gpu:
                    correct=correct and status in mi.GPU_OK
                    if config.get("resident"):
                        correct=correct and "GPU-resident frames" in detail
                issues+=not correct
                print(f"{path.name}: {status}, {elapsed:.2f}s, {'PASS' if correct else 'REVIEW'}")
                print(" ",detail,flush=True)
        print("\nReview findings:",issues,"— synthetic checks cannot guarantee detection of all damage.")
        return int(bool(issues))

if __name__=="__main__":
    raise SystemExit(main())
