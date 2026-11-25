"""Hardsub -> SRT for a folder of episodes with DubSync's auto-calibrated ensemble
extractor. Existing SRTs are skipped, so it is resumable.
Detection (CPU) runs for --workers episodes at once in separate processes; OCR (network)
for up to two episodes at a time while the next ones are detected. Each episode is
processed exactly as on its own, so the output does not change with --workers.
usage: hsocr_batch.py VIDEO_DIR OUT_DIR [--first N --last N] [--workers N] [--pattern RE]"""
import argparse
import concurrent.futures as cf
import os
import re
import sys
import time

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)
from dubsync import hsocr  # noqa: E402


def log(m):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), m, flush=True)


def _detect(path, n):
    """Runs in a worker process."""
    return hsocr.detect_phase(path, log=lambda m: log(f"{n:04d}: {m}"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video_dir")
    ap.add_argument("out_dir")
    ap.add_argument("--first", type=int, default=0)
    ap.add_argument("--last", type=int, default=10 ** 9)
    ap.add_argument("--workers", type=int, default=2, help="episodes detected at once")
    ap.add_argument("--pattern", default=r"(\d+)", help="regex whose first group is the episode number")
    a = ap.parse_args()
    if not os.path.isdir(a.video_dir):
        # a glob pattern keeps non-ASCII folder names out of .bat files
        import glob
        hits = [p for p in glob.glob(a.video_dir) if os.path.isdir(p)]
        if len(hits) != 1:
            sys.exit(f"video folder not found (or ambiguous): {a.video_dir} -> {hits}")
        a.video_dir = hits[0]
    os.makedirs(a.out_dir, exist_ok=True)

    vids = []
    for f in sorted(os.listdir(a.video_dir)):
        m = re.search(a.pattern, f)
        if m and f.lower().endswith((".mkv", ".mp4")) and a.first <= int(m.group(1)) <= a.last:
            vids.append((int(m.group(1)), f))
    todo = [(n, f) for n, f in vids
            if not os.path.exists(os.path.join(a.out_dir, os.path.splitext(f)[0] + ".srt"))]
    log(f"{len(todo)} of {len(vids)} episodes to do ({a.workers} detecting at once)")

    det = cf.ProcessPoolExecutor(a.workers)
    ocr = cf.ThreadPoolExecutor(2)
    pending_ocr = []

    def finish(fut, n, t0):
        try:
            k = fut.result()
            log(f"{n:04d}: {k} lines ({time.time() - t0:.0f}s)")
        except Exception as ex:
            log(f"{n:04d}: FAILED {ex!r}")

    # keep at most workers + 1 detections queued so decoded episodes do not pile up
    queue = list(todo)
    running = {}
    while queue or running or pending_ocr:
        while queue and len(running) < a.workers + 1:
            n, f = queue.pop(0)
            running[det.submit(_detect, os.path.join(a.video_dir, f), n)] = (n, f, time.time())
        if running:
            done, _ = cf.wait(list(running), return_when=cf.FIRST_COMPLETED)
            for fut in done:
                n, f, t0 = running.pop(fut)
                try:
                    st = fut.result()
                except Exception as ex:
                    log(f"{n:04d}: FAILED {ex!r}")
                    continue
                sp = os.path.join(a.out_dir, os.path.splitext(f)[0] + ".srt")
                lg = lambda m, n=n: log(f"{n:04d}: {m}")
                pending_ocr.append((ocr.submit(hsocr.ocr_phase, st, sp, log=lg), n, t0))
        # report finished OCR jobs; wait for one if nothing else is left to do
        still = []
        for fut, n, t0 in pending_ocr:
            if fut.done() or (not queue and not running and fut is pending_ocr[0][0]):
                finish(fut, n, t0)
            else:
                still.append((fut, n, t0))
        pending_ocr = still
    det.shutdown()
    ocr.shutdown()
    log("all done")


if __name__ == "__main__":
    main()
