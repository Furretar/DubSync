"""Hardsub -> SRT. A redesign of Furretar/Hardsub-Extract-OCR without VideoSubFinder:

1. ffmpeg decodes only the subtitle band, in grayscale, straight into numpy.
2. Each frame gets a text mask: bright pixels next to dark outline pixels (white
   subtitles with a black border). Pixels lit in most of the episode (a channel logo)
   are dropped. A subtitle event starts when the mask appears or changes and ends when
   it disappears or changes, so timings are frame-accurate.
3. Each event keeps a median of a few of its frames, cropped tight around its text.
4. Google Lens (chrome-lens-py, in-process and concurrent) reads many crops stitched
   into one image per request; words are assigned back to crops by position.

    python -m dubsync.hsocr VIDEO_OR_DIR OUT_DIR [--crop L,R,T,B] [--workers N]"""
import argparse
import asyncio
import concurrent.futures as cf
import json
import os
import re
import subprocess
import sys
import time
from functools import lru_cache

import numpy as np
from scipy.ndimage import binary_closing, binary_dilation, maximum_filter, minimum_filter, uniform_filter1d

# subtitle band as fractions: left, right from the left edge; top, bottom from the bottom
DEFAULT_CROP = (0.02, 0.98, 0.30, 0.0)
DET_WIDTH = 1920         # band kept at full resolution: 1280 cost ~5 points of OCR recall at 1080p
DET_STEP_OVER = 1000     # wider bands are subsampled 2x for detection only
LOGO = re.compile(r"^(名[侦偵]探)?柯南$|^名[侦偵]探$")


@lru_cache(maxsize=16)
def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,r_frame_rate,sample_aspect_ratio:format=duration",
                          "-of", "json", path], capture_output=True, text=True, check=True).stdout
    j = json.loads(out)
    s = j["streams"][0]
    num, den = s["r_frame_rate"].split("/")
    return int(s["width"]), int(s["height"]), float(num) / float(den), float(j["format"]["duration"])


def band_geometry(w, h, crop):
    L, R, T, B = crop
    x0, x1 = int(w * L) // 2 * 2, int(w * R) // 2 * 2
    y0, y1 = int(h * (1 - T)) // 2 * 2, int(h * (1 - B)) // 2 * 2
    bw, bh = x1 - x0, y1 - y0
    scale = min(1.0, DET_WIDTH / bw)
    ow, oh = int(bw * scale) // 2 * 2, int(bh * scale) // 2 * 2
    return x0, y0, bw, bh, ow, oh


@lru_cache(maxsize=8)
def frame_times(path):
    """Presentation time of every video frame (container packets, no decoding). Handles
    a non-zero start and variable frame rate, which frame_index / fps does not."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "packet=pts_time", "-of", "csv=p=0", path], capture_output=True, text=True).stdout
    t = []
    for line in out.split():
        line = line.strip().strip(",")
        try:
            t.append(float(line))
        except ValueError:
            pass
    return np.sort(np.array(t))


def frames(path, crop, start=None, dur=None, threads=0):
    """Yield (index, uint8 HxW) frames of the subtitle band."""
    w, h, fps, _ = probe(path)
    x0, y0, bw, bh, ow, oh = band_geometry(w, h, crop)
    vf = f"crop={bw}:{bh}:{x0}:{y0},scale={ow}:{oh}:flags=area,format=gray"
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-threads", str(threads)]   # 0 = all cores: ~1.8x faster than 4
    if start is not None:
        cmd += ["-ss", str(start)]
    cmd += ["-i", path]
    if dur is not None:
        cmd += ["-t", str(dur)]
    # passthrough: one output frame per decoded frame, so frame i matches timestamp i
    cmd += ["-map", "0:v:0", "-vf", vf, "-fps_mode", "passthrough", "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=ow * oh * 64)
    n = ow * oh
    chunk = n * 32
    # a reader thread keeps ffmpeg decoding while frames are processed: through the small
    # Windows pipe alone, decoding and detection took turns (~70 s of waiting at 1080p)
    import queue
    import threading
    q = queue.Queue(maxsize=16)
    stop = threading.Event()

    def reader():
        try:
            while not stop.is_set():
                parts, got = [], 0
                while got < chunk:
                    b = p.stdout.read(chunk - got)
                    if not b:
                        break
                    parts.append(b); got += len(b)
                if parts:
                    q.put(b"".join(parts))
                if got < chunk:
                    break
        finally:
            q.put(None)

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    i = 0
    try:
        while True:
            buf = q.get()
            if buf is None:
                break
            k = len(buf) // n
            arr = np.frombuffer(buf[:k * n], np.uint8).reshape(k, oh, ow)
            for j in range(k):
                yield i, arr[j]
                i += 1
    finally:
        stop.set()
        if p.poll() is None:
            p.kill()
        while th.is_alive():          # unblock a reader waiting on a full queue
            try:
                q.get(timeout=0.1)
            except queue.Empty:
                pass
        p.stdout.close()
        p.wait()


def text_mask(fr, mode="light", bright=185, dark=70, r=2):
    """Text-like pixels in one frame (H, W) or a batch (N, H, W).
    light: bright strokes with a dark pixel within r (white/yellow text, dark border).
    dark:  dark strokes with a bright pixel within r (dark text, light border)."""
    size = (1, 2 * r + 1, 2 * r + 1) if fr.ndim == 3 else 2 * r + 1
    stroke = STROKE or mode.endswith("+stroke")
    if mode.startswith("dark"):
        m = (fr < dark) & (maximum_filter(fr, size=size) > bright)
        return _two_sided(m, fr > bright, 2 * r + 1) if stroke else m
    m = (fr > bright) & (minimum_filter(fr, size=size) < dark)
    return _two_sided(m, fr < dark, 2 * r + 1) if stroke else m


def _shift(a, k, axis):
    """a shifted by k along axis (positive: towards higher indices), zero-filled."""
    out = np.zeros_like(a)
    n = a.shape[axis]
    if abs(k) >= n:
        return out
    dst = [slice(None)] * a.ndim; src = [slice(None)] * a.ndim
    if k > 0:
        dst[axis], src[axis] = slice(k, None), slice(None, n - k)
    else:
        dst[axis], src[axis] = slice(None, n + k), slice(-k, None)
    out[tuple(dst)] = a[tuple(src)]
    return out


def _any_within(e, r, axis, sign):
    """out[i] = any(e[i - sign*k] for k in 1..r): an edge within r on one side."""
    acc = _shift(e, sign, axis)          # width 1
    w = 1
    while w < r:
        k = min(w, r - w)                # doubling: width w -> w + k
        acc |= _shift(acc, sign * k, axis)
        w += k
    return acc


def _two_sided(m, edge, r=5):
    """Keep only pixels with an edge pixel on both sides (left and right, or above and
    below) within r: thin character strokes, not the rim of a large bright area."""
    ax_w, ax_h = edge.ndim - 1, edge.ndim - 2
    horiz = _any_within(edge, r, ax_w, 1) & _any_within(edge, r, ax_w, -1)
    vert = _any_within(edge, r, ax_h, 1) & _any_within(edge, r, ax_h, -1)
    return m & (horiz | vert)


def text_masks(fr, modes, bright=185, dark=70, r=2):
    """text_mask for several modes at once, sharing the min/max filters."""
    out, base = {}, {}
    for mode in modes:
        b_ = "dark" if mode.startswith("dark") else "light"
        if b_ not in base:
            if b_ == "dark":
                base[b_] = ((fr < dark) & (_mm(fr, r, np.maximum) > bright), fr > bright)
            else:
                base[b_] = ((fr > bright) & (_mm(fr, r, np.minimum) < dark), fr < dark)
        m, edge = base[b_]
        out[mode] = _two_sided(m, edge, 2 * r + 1) if (STROKE or mode.endswith("+stroke")) else m
    return out


def _mm(a, r, op):
    """(2r+1)x(2r+1) min (op=np.minimum) or max filter over the last two axes. Same
    result as scipy's minimum/maximum_filter (reflect mode = window clamped to the
    image for min/max), ~3x faster on these small images."""
    for axis in (a.ndim - 1, a.ndim - 2):
        out = a.copy()
        n = a.shape[axis]
        for k in range(1, min(r, n - 1) + 1):
            hi = [slice(None)] * a.ndim; lo = [slice(None)] * a.ndim
            hi[axis] = slice(k, None); lo[axis] = slice(None, n - k)
            hi, lo = tuple(hi), tuple(lo)
            op(out[hi], a[lo], out=out[hi])
            op(out[lo], a[hi], out=out[lo])
        a = out
    return a


def _dil(m, r=1):
    """(2r+1)x(2r+1) binary dilation."""
    return _mm(m.view(np.uint8), r, np.maximum).view(bool)


def _masked_frames(path, crop, step_for, mode="light", batch=32):
    """(i, frame, mask) with masks computed a batch at a time."""
    buf = []
    for i, fr in frames(path, crop):
        if STRIDE > 1 and i % STRIDE:
            continue                     # detection on every STRIDE-th frame (speed test)
        buf.append((i, fr))
        if len(buf) == batch:
            yield from _flush(buf, step_for, mode)
            buf = []
    if buf:
        yield from _flush(buf, step_for, mode)


def _flush(buf, step_for, mode):
    st = step_for(buf[0][1])
    arr = np.stack([fr[::st, ::st] for _, fr in buf])
    ms = text_mask(arr, mode)
    for (i, fr), m in zip(buf, ms):
        yield i, fr, m


@lru_cache(maxsize=8)
def keyframe_count(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "packet=flags", "-of", "csv=p=0", path], capture_output=True, text=True).stdout
    return sum(1 for x in out.split() if "K" in x)


def _keyframes(path, vf, w, h, n):
    """About n frames spread over the video, decoding keyframes only (1-3 s per episode,
    against ~100 seeks of 0.1-0.2 s each). Falls back to seeking if the video has
    too few keyframes to cover it."""
    nk = keyframe_count(path)
    if nk < 0.5 * n:
        return None
    k = max(1, nk // n)
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-threads", "0", "-skip_frame", "nokey", "-i", path,
           "-map", "0:v:0", "-vf", f"select=not(mod(n\\,{k})),{vf}", "-fps_mode", "passthrough",
           "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    m = len(raw) // (w * h)
    if m < 0.5 * n:
        return None
    return list(np.frombuffer(raw[:m * w * h], np.uint8).reshape(m, h, w))


def static_mask(path, crop, samples=80, mode="light", frames_=None):
    """Pixels that look like text in most of the episode (logo, burnt-in channel bug).
    frames_: band frames already sampled (shared between detection modes)."""
    if frames_ is None:
        frames_ = band_samples(path, crop, samples)
    if not frames_:
        return None
    acc = None
    for fr in frames_:
        st = 2 if fr.shape[1] > DET_STEP_OVER else 1
        m = text_mask(fr[::st, ::st], mode)
        acc = m.astype(np.int32) if acc is None else acc + m
    # a logo is on screen nearly all the time; dialogue in a fixed spot can reach ~60%
    return binary_dilation(acc >= 0.75 * len(frames_), iterations=3)


def band_samples(path, crop, samples=80):
    """Subtitle-band frames (detection geometry) spread over the episode."""
    w, h, _, dur = probe(path)
    x0, y0, bw, bh, ow, oh = band_geometry(w, h, crop)
    vf = f"crop={bw}:{bh}:{x0}:{y0},scale={ow}:{oh}:flags=area,format=gray"
    if FAST_SAMPLE:
        got = _keyframes(path, vf, ow, oh, samples)
        if got:
            return got
    def grab(t):
        for _, fr in frames(path, crop, start=float(t), dur=0.05, threads=1):
            return fr.copy()
    with cf.ThreadPoolExecutor(SEEK_WORKERS) as ex:   # same frames as one by one, ~6x sooner
        got = list(ex.map(grab, np.linspace(dur * 0.05, dur * 0.95, samples)))
    return [g for g in got if g is not None]


# ---------------------------------------------------------------- calibration

def _sample_full(path, n=100, width=640):
    """n frames spread over the video, whole frame, grayscale, scaled to `width`."""
    w, h, fps, dur = probe(path)
    oh = int(h * width / w) // 2 * 2
    if FAST_SAMPLE:
        got = _keyframes(path, f"scale={width}:{oh}:flags=area,format=gray", width, oh, n)
        if got:
            return got, (w, h)
    def grab(t):
        raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-ss", f"{t:.2f}", "-i", path,
                              "-frames:v", "1", "-vf", f"scale={width}:{oh}:flags=area,format=gray",
                              "-f", "rawvideo", "-"], capture_output=True).stdout
        return np.frombuffer(raw, np.uint8).reshape(oh, width) if len(raw) == width * oh else None
    with cf.ThreadPoolExecutor(SEEK_WORKERS) as ex:
        got = list(ex.map(grab, np.linspace(dur * 0.03, dur * 0.97, n)))
    return [g for g in got if g is not None], (w, h)


def calibrate(path, log=None):
    """Find the subtitle style (light or dark text), band height and width from ~100
    frames: subtitle rows light up in a large share of frames at one height, scenery
    does not. Leaves room for a second line above (two speakers at once) and errs wide."""
    S, (w, h) = _sample_full(path)
    if len(S) < 10:
        return {"mode": "light", "crop": DEFAULT_CROP, "found": False}
    H, W = S[0].shape
    best = None
    scores = {}
    # +stroke keeps only thin strokes with an edge on both sides: it rescues small text
    # beside bright scenery but loses soft, blurry low-res text, so the video decides
    for mode in ("light", "dark", "light+stroke", "dark+stroke"):
        M = np.stack([text_mask(f, mode, r=1) for f in S])
        static = M.mean(0) >= 0.75
        M &= ~static
        core = slice(int(W * 0.15), int(W * 0.85))      # subtitles are centred
        rows = (M[:, :, core].sum(2) >= max(3, W * 0.01))  # frame x row: row holds text
        occ = np.convolve(rows.mean(0), np.ones(3) / 3, "same")
        # text needs room above and below: rows at the very edge of the frame are a
        # letterbox rim or a channel bug, which beat sparse subtitles (Conan 701/717/736)
        edge = max(1, int(0.02 * H))
        occ[:edge] = 0
        occ[-edge:] = 0
        peak = int(np.argmax(occ))
        score = occ[peak] - np.median(occ)
        scores[mode] = (score, mode, M, occ, peak)
    # for bordered white text the dark test tracks the border ring; whichever forms the
    # cleaner band wins (on Conan 800 the border did: +12 points recall)
    base = max((scores["light"], scores["dark"]), key=lambda x: x[0])
    st = scores[base[1] + "+stroke"]
    # the stroke test only collapses when it breaks the text (soft low-res outlines:
    # Conan Mainland 480p 0.49 -> 0.22); otherwise it is the safer choice beside scenery
    best = st if st[0] >= 0.85 * base[0] else base
    score, mode, M, occ, peak = best
    if score < 0.12:
        if log:
            log(f"calibration: no clear subtitle band (score {score:.2f}); using defaults")
        return {"mode": "light", "crop": DEFAULT_CROP, "found": False, "score": float(score)}
    thr = 0.35 * occ[peak]
    a = b = peak
    while a > 0 and occ[a - 1] >= thr:
        a -= 1
    while b < H - 1 and occ[b + 1] >= thr:
        b += 1
    lh = max(4, b - a + 1)                                  # one line's height
    top = max(0, a - int(1.4 * lh) - int(0.02 * H))         # room for a second line above
    bot = min(H, b + int(1.4 * lh) + int(0.02 * H))         # ...or below it
    cols = M[:, a:b + 1, :].sum((0, 1)).astype(float)
    on = np.flatnonzero(cols >= max(1, 0.02 * cols.max()))
    pad = int(0.04 * W)
    left = max(0, on.min() - pad) if len(on) else 0
    right = min(W, on.max() + pad) if len(on) else W
    crop = (left / W, right / W, 1 - top / H, 1 - bot / H)
    if log:
        log(f"calibration: {mode} text, line {lh / H * 100:.1f}% of height at "
            f"{(1 - (a + b) / 2 / H) * 100:.0f}% from bottom; crop L{crop[0]:.2f} R{crop[1]:.2f} "
            f"T{crop[2]:.2f} B{crop[3]:.2f} (score {score:.2f})")
    return {"mode": mode, "crop": crop, "found": True, "line_frac": (a / H, (b + 1) / H), "score": float(score),
            "scores": {k: float(v[0]) for k, v in scores.items()}}


def _centre_cluster(m, gap_frac=None):
    """The subtitle's run of text columns. Subtitles are usually centred but not always
    (some movies place lines near the speaker), so the run with the most text wins, with
    a mild bonus for covering the centre. Neighbouring runs with real text are joined so a
    line with wide spaces stays whole; distant specks and logo remnants are dropped."""
    cols = m.sum(0)
    xs = np.flatnonzero(cols)
    if len(xs) == 0:
        return m
    ys = np.flatnonzero(m.any(1))
    ch = max(4, ys[-1] - ys[0] + 1)            # ~ one character's width
    gap = max(4, int(1.6 * ch))
    runs, s0 = [], xs[0]
    for a_, b_ in zip(xs[:-1], xs[1:]):
        if b_ - a_ > gap:
            runs.append([s0, a_]); s0 = b_
    runs.append([s0, xs[-1]])
    mass = [cols[r[0]:r[1] + 1].sum() for r in runs]
    c = m.shape[1] / 2
    score = [ms * (1.3 if r[0] <= c <= r[1] else 1.0) for r, ms in zip(runs, mass)]
    k = int(np.argmax(score))
    lo, hi = runs[k]
    # grow left/right over runs that hold real text and sit close by
    i = k - 1
    while i >= 0 and mass[i] >= 0.15 * mass[k] and lo - runs[i][1] <= 3 * ch:
        lo = runs[i][0]; i -= 1
    i = k + 1
    while i < len(runs) and mass[i] >= 0.15 * mass[k] and runs[i][0] - hi <= 3 * ch:
        hi = runs[i][1]; i += 1
    out = np.zeros_like(m)
    out[:, lo:hi + 1] = m[:, lo:hi + 1]
    return out


def grid(m, cell=8):
    h, w = m.shape
    h2, w2 = h // cell * cell, w // cell * cell
    return m[:h2, :w2].reshape(h2 // cell, cell, w2 // cell, cell).any(axis=(1, 3))


BINARIZE = False
# tried and measured worse on the evaluation set (kept for experiments): subtracting
# what was on screen before and after a line, and splitting lines on change spikes
BG_SUB = False
SPIKE = False
# keyframe sampling is 10x faster but keyframes sit on scene cuts, where subtitles are
# rarer: calibration scores fell 0.42 -> 0.24 on Conan 800 and picked another mode
FAST_SAMPLE = False
SEEK_WORKERS = 8
STRIDE = 2        # detect on every 2nd frame: 1.7x faster, eval R +0.05 P +0.12 (cue edges +-1 frame)
STROKE = False   # two-sided stroke test (thin text strokes vs. rims of bright areas)


def _drop_bright_background(img, bright=160, dark=90, area=None):
    """On bright scenes the crop is white text + dark outline + white background, which
    OCR sees as hollow outlines. Bright areas connected to the crop edge (not enclosed
    by an outline) are background: turn them black so only the text fill stays white."""
    from scipy.ndimage import label
    # area: size of the whole band the crop came from (the shares were tuned on that)
    area = area or img.size
    b = img > bright
    if np.count_nonzero(b) < 0.25 * area:   # normal dark/mixed background: leave untouched
        return img
    walls = binary_dilation(img < dark, iterations=1)   # close small gaps in the outline
    open_ = b & ~walls
    lab, n = label(open_)
    if n == 0:
        return img
    edge = np.unique(np.r_[lab[0], lab[-1], lab[:, 0], lab[:, -1]])
    bg = np.isin(lab, edge[edge > 0])
    out = img.copy()
    out[bg] = 0
    if np.count_nonzero(out > bright) < 0.02 * area:  # nothing enclosed left: keep the original
        return img
    return out
STRIP_H = 56      # OCR text height per line in the stitched image
# Lens locale hint (BCP 47, e.g. "zh"); "" lets Lens detect the language of the text itself
OCR_LANG = ""


def _otsu(v):
    h = np.bincount(v.ravel(), minlength=256).astype(float)
    p = h / max(1, h.sum())
    w = np.cumsum(p); mu = np.cumsum(p * np.arange(256)); mt = mu[-1]
    sb = (mt * w - mu) ** 2 / np.maximum(w * (1 - w), 1e-12)
    return int(np.argmax(sb))


def _text_region(stable, step, line=None):
    """Rows of the text line(s) and the centred column cluster of a stable mask.
    line: (top, bottom) rows where calibration found the usual subtitle line; the main
    line is taken from there (scenery elsewhere can outweigh a 2-3 character line) and a
    second line directly above it is kept too."""
    stable = stable.copy()
    near = None
    if line is not None:
        ea, eb = line
        lh = max(2, eb - ea + 1)
        stable[:max(0, ea - int(1.7 * lh))] = False
        stable[min(len(stable), eb + int(1.7 * lh) + 1):] = False   # 2nd line above or below
        near = (ea - int(0.3 * lh), eb + int(0.3 * lh))
    rows = stable.sum(1)
    if rows.max() == 0:
        return None
    ref_max = rows.max()
    if near is not None and rows[max(0, near[0]):near[1] + 1].max(initial=0) > 0:
        ref_max = rows[max(0, near[0]):near[1] + 1].max()
    on = rows >= max(1, 0.08 * ref_max)
    ys = np.flatnonzero(on)
    if len(ys) == 0:
        return None
    # rows inside one line can dip (between strokes): only a real gap separates lines
    lh_est = (line[1] - line[0] + 1) if line is not None else max(8, int(0.5 * (ys[-1] - ys[0] + 1)))
    gap = max(3, int(0.3 * lh_est))
    runs, s0 = [], ys[0]
    for a, b in zip(ys[:-1], ys[1:]):
        if b - a > gap:
            runs.append([s0, a]); s0 = b
    runs.append([s0, ys[-1]])
    mass = lambda r: rows[r[0]:r[1] + 1].sum()
    if line is not None:
        # the run with the most text inside the calibrated line rows (not merely touching them)
        in_line = lambda r: rows[max(r[0], line[0]):min(r[1], line[1]) + 1].sum()
        best = max(runs, key=in_line)
        if in_line(best) == 0:
            best = max(runs, key=mass)
    else:
        best = max(runs, key=mass)
    th = best[1] - best[0] + 1
    keep = [r for r in runs if r is best or (mass(r) > 0.12 * mass(best) and (r[1] - r[0] + 1) > 0.5 * th
                                             and min(abs(r[0] - best[1]), abs(best[0] - r[1])) < 1.6 * th)]
    y0, y1 = min(r[0] for r in keep), max(r[1] for r in keep)
    band = np.zeros_like(stable)
    band[y0:y1 + 1] = stable[y0:y1 + 1]
    band = _centre_cluster(band)
    if band.sum() < 20:
        return None
    return band


def detect(path, crop=DEFAULT_CROP, min_dur=0.25, progress=None, mode="light", line_frac=None):
    """List of events: dict(start, end, image uint8). See detect_multi."""
    return detect_multi(path, crop, [mode], min_dur, progress, line_frac)[0]


def detect_multi(path, crop=DEFAULT_CROP, modes=("light",), min_dur=0.25, progress=None, line_frac=None):
    """One list of events per mode, from a single decode of the video. Subtitles are
    told apart from scenery by staying put: only pixels that look like text in most of an
    event's frames count, and the OCR image keeps just those (dilated) on black."""
    w, h, fps, dur = probe(path)
    T = frame_times(path)
    samples = band_samples(path, crop)
    dets = [_Detector(mode, static_mask(path, crop, mode=mode, frames_=samples), T, fps, min_dur, line_frac,
                      (w, h, crop)) for mode in modes]
    del samples
    step_for = lambda fr: 2 if fr.shape[1] > DET_STEP_OVER else 1
    last_report = time.time()
    buf = []

    def flush():
        st = step_for(buf[0][1])
        arr = np.stack([fr[::st, ::st] for _, fr in buf])
        ms = text_masks(arr, modes)
        for d in dets:
            mm = ms[d.mode]
            if d.static is not None:
                mm = mm & ~d.static
            mds = _dil(mm)
            for (i, fr), m, md in zip(buf, mm, mds):
                d.feed(i, fr, m, st, md)

    for i, fr in frames(path, crop):
        if STRIDE > 1 and i % STRIDE:
            continue                     # detection on every STRIDE-th frame (speed test)
        buf.append((i, fr))
        if len(buf) == 32:
            flush(); buf = []
        if progress and time.time() - last_report > 5:
            progress(i / max(1, fps * dur))
            last_report = time.time()
    if buf:
        flush()
    for d in dets:
        d.finish(max(len(T), int(dur * fps)))
    return [d.events for d in dets]


def _median(v):
    """np.median of a short list of ints, without the array round trip."""
    v = sorted(v); n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


class _Detector:
    """Event segmentation for one mask mode; fed frame by frame."""

    def __init__(self, mode, static, T, fps, min_dur, line_frac, geom):
        self.mode, self.static, self.T, self.fps, self.min_dur = mode, static, T, fps, min_dur
        self.line_frac, self.geom = line_frac, geom
        self.events, self.cur, self.miss = [], None, 0
        self.min_px = None
        self.step = 1
        self.line_rows = None
        self.last_m = self.prev_frame_m = None

    def tf(self, i):
        T = self.T
        if 0 <= i < len(T):
            return float(T[i])
        return float(T[-1] if len(T) else 0) + (i - len(T) + 1) / self.fps

    def _setup(self, fr, step):
        w, h, crop = self.geom
        self.step = step
        if self.line_frac is not None:
            x0_, y0_, bw_, bh_, ow_, oh_ = band_geometry(w, h, crop)
            sc = oh_ / bh_ / step
            self.line_rows = (int((self.line_frac[0] * h - y0_) * sc), int((self.line_frac[1] * h - y0_) * sc))
        Hd, Wd = fr[::step, ::step].shape
        self.rows_area = np.zeros((Hd, Wd), bool)
        if self.line_rows is not None:
            lh_d = max(2, self.line_rows[1] - self.line_rows[0] + 1)
            self.rows_area[max(0, self.line_rows[0] - int(1.7 * lh_d)):self.line_rows[1] + int(1.7 * lh_d) + 1] = True
        else:
            lh_d = max(4, int(Hd * 0.3))     # no calibration: assume a line ~30% of the band
            self.rows_area[:] = True
        self.char_px = 0.3 * lh_d * lh_d     # mask pixels of about one character
        # background noise gives ~0.1% of the band; one short subtitle line gives >1%
        # low on purpose: a two-character line must count (scenery is filtered later)
        self.min_px = max(40, fr[::step, ::step].size // 1500)

    def _new(self, i, fr, m):
        return {"start": i, "frames": [fr.copy()], "cnt": m.astype(np.uint16), "nm": 1, "n": 1, "first": m.copy(),
                "sizes": [int(np.count_nonzero(m))], "prev": m, "pre": self.prev_frame_m, "xors": []}

    @staticmethod
    def _stable(c):
        if c["nm"] <= 2:
            return c["cnt"] >= c["nm"]
        return c["cnt"] >= 0.6 * c["nm"]

    def feed(self, i, fr, m, step, md=None):
        """m: text mask (logo already removed when md is given), md: its 3x3 dilation."""
        if self.min_px is None:
            self._setup(fr, step)
        if md is None:
            if self.static is not None:
                m = m & ~self.static
            md = _dil(m)
        cur = self.cur
        cnz = np.count_nonzero
        npx = cnz(m)
        self.prev_frame_m, self.last_m = self.last_m, m
        # a line has ended when most of its text is gone, even if scenery noise remains
        present = npx >= self.min_px and (cur is None or npx >= 0.3 * _median(cur["sizes"][-50:]))
        if present:
            if cur is None:
                self.cur = self._new(i, fr, m)
                self.miss = 0
                return
            ref = self._stable(cur) if cur["nm"] >= 3 else cur["first"]
            # the reference changes rarely once a line is up: reuse its dilations
            rc = cur.get("refc")
            if rc is None or not np.array_equal(rc[0], ref):
                rc = cur["refc"] = (ref, _dil(ref), _dil(ref, 2), cnz(ref))
            ref, refd, area, nref = rc
            kept = cnz(m & refd) / max(1, nref)
            gone = cnz(ref & ~md) / max(1, nref)
            nn = cnz(m & ~refd)
            new = nn / max(1, npx)
            grow = nn / max(1, nref)
            # sharpest cue for back-to-back lines: inside the text area, consecutive frames
            # are near-identical while a line is shown and change wholesale at a switch
            pm = cur["prev"]
            flip = cnz((m ^ pm) & area) / max(1, cnz((m | pm) & area))
            # static scenery dilutes those ratios: a line change is also a spike in the
            # frame-to-frame change of the subtitle rows, far above the event's usual level
            spike = False
            if SPIKE:
                xr = cnz((m ^ pm) & self.rows_area)
                xs_ = cur["xors"]
                spike = len(xs_) >= 3 and xr > max(4 * np.median(xs_[-30:]), 1.5 * self.char_px)
                xs_.append(xr)
            if nref > 20 and (spike or flip > 0.45 or gone > 0.4 or grow > 1.0 or (new > 0.5 and kept < 0.75)):
                self.close(i, post=m)
                self.cur = self._new(i, fr, m)
                self.miss = 0
                return
            self.miss = 0
            cur["n"] += 1
            cur["cnt"] += m
            cur["nm"] += 1
            cur["sizes"].append(npx)
            cur["prev"] = m
            if len(cur["frames"]) < 40 or (cur["n"] % 4 == 0 and len(cur["frames"]) < 120):
                cur["frames"].append(fr.copy())
        elif cur is not None:
            self.miss += 1
            if self.miss >= 2:
                self.close(i - 1, post=m)

    def finish(self, end_i):
        if self.cur is not None:
            self.close(end_i)

    def close(self, end_i, post=None):
        c, self.cur = self.cur, None
        tf, step, line_rows, mode = self.tf, self.step, self.line_rows, self.mode
        if not c or tf(end_i) - tf(c["start"]) < self.min_dur:
            return
        st_ = self._stable(c)
        if BG_SUB and c["pre"] is not None and post is not None:
            # static scenery is there before and after the line; the subtitle is not
            bg = maximum_filter((c["pre"] & post).view(np.uint8), size=5).view(bool)
            txt = st_ & ~bg
            if txt.sum() >= 20 and txt.sum() >= 0.25 * st_.sum():
                st_ = txt
        region = _text_region(st_, step, line_rows)
        if region is None:
            # nothing stayed put (e.g. two lines merged into one event): fall back to the
            # text of the event's first frame rather than losing the line
            region = _text_region(c["first"], step, line_rows)
            if region is None:
                return
        fr = c["frames"]
        ys, xs = np.nonzero(region)
        lhp = (line_rows[1] - line_rows[0] + 1) if line_rows is not None else (ys.max() - ys.min() + 1)
        pad = max(7, int(0.25 * lhp))
        y0, y1 = max(0, ys.min() - pad), min(region.shape[0], ys.max() + pad + 1)
        x0, x1 = max(0, xs.min() - pad), min(region.shape[1], xs.max() + pad + 1)
        # only the kept crop is needed: the median of 7 whole 1080p bands cost ~10 ms an event
        cy, cx = slice(y0 * step, y1 * step), slice(x0 * step, x1 * step)
        pick = [fr[int(k)][cy, cx] for k in np.linspace(0, len(fr) - 1, min(7, len(fr)))]
        med = np.median(np.stack(pick), axis=0).astype(np.uint8)
        # generous: strokes are only partly caught by the outline test in each frame
        keep = binary_dilation(binary_closing(region, iterations=2), iterations=max(6, pad - 1))
        if step > 1:
            keep = np.repeat(np.repeat(keep, step, 0), step, 1)
        keep = keep[cy, cx][:med.shape[0], :med.shape[1]]
        base = med if not mode.startswith("dark") else 255 - med
        if BINARIZE:
            # crisp light-on-black text, like VideoSubFinder's cleaned images
            vals = base[keep]
            thr = _otsu(vals) if vals.size else 128
            base = np.where(base > thr, 255, 0).astype(np.uint8)
        img = np.where(keep, base, 0).astype(np.uint8)
        img = _drop_bright_background(img, area=fr[0].size)
        rows = region.any(1)
        runs = np.flatnonzero(np.diff(np.r_[0, rows.astype(np.int8), 0]) == 1)
        nl = len(runs)
        if line_rows is not None:
            # two lines can touch and look like one block: use the block's height too
            lh_ = max(2, line_rows[1] - line_rows[0] + 1)
            nl = max(nl, int(round((ys.max() - ys.min() + 1) / lh_)))
        self.events.append({"start": tf(c["start"]), "end": tf(end_i), "nlines": max(1, min(3, nl)),
                            "image": img})


# ---------------------------------------------------------------- OCR

def _strip(img, target_h=56):
    from PIL import Image
    im = Image.fromarray(img)
    s = target_h / im.height
    return im.resize((max(1, int(im.width * s)), target_h), Image.LANCZOS)


def stitch(imgs, max_w=1400, gap=26, max_area=1_400_000):
    """Group crops into stitched images; returns [(PIL image, [(event_idx, y0, y1)])].
    imgs: (key, image) or (key, image, n_lines); two-line crops get twice the height."""
    from PIL import Image
    pages, cur, cur_h, cur_w = [], [], gap, 0
    for item in imgs:
        k, img = item[0], item[1]
        nl = item[2] if len(item) > 2 else 1
        s = _strip(img, STRIP_H * nl)
        if s.width > max_w:
            s = s.resize((max_w, int(s.height * max_w / s.width)))
        w_new = max(cur_w, s.width)
        if cur and (w_new * (cur_h + s.height + gap) > max_area):
            pages.append((cur, cur_w, cur_h)); cur, cur_h, cur_w = [], gap, 0
            w_new = s.width
        cur.append((k, s)); cur_h += s.height + gap; cur_w = w_new
    if cur:
        pages.append((cur, cur_w, cur_h))
    out = []
    for items, W, H in pages:
        W = max(W, 200)
        page = Image.new("L", (W, H), 0)   # dark page like the original background
        y = gap
        spans = []
        for k, s in items:
            page.paste(s, ((W - s.width) // 2, y))
            spans.append((k, y, y + s.height))
            y += s.height + gap
        out.append((page, spans))
    return out


async def _ocr_pages(pages, concurrency=8, progress=None):
    from chrome_lens_py import LensAPI
    api = LensAPI(max_concurrent=concurrency, max_retries=4)
    sem = asyncio.Semaphore(concurrency)
    done = 0
    failed = []

    async def one(page):
        nonlocal done
        img, spans = page
        r = None
        async with sem:
            for attempt in range(6):
                try:
                    r = await api.process_image(img, ocr_language=OCR_LANG, output_format="lines")
                    break
                except Exception as ex:  # network hiccup or Lens 5xx: back off and retry
                    if attempt < 5:
                        await asyncio.sleep(3 * (attempt + 1))
        if r is None:
            failed.append(page)          # handled after the main pass, never fatal
            return {}
        H = img.height
        texts = {k: [] for k, _, _ in spans}
        for wd in r.get("word_data") or []:
            g = wd.get("geometry") or {}
            cy = g.get("center_y", 0) * H
            cx = g.get("center_x", 0)
            for k, y0, y1 in spans:
                if y0 - 8 <= cy <= y1 + 8:
                    texts[k].append((cy, cx, wd["word"] + (wd.get("separator") or ""), g.get("height", 0) * H))
                    break
        done += 1
        if progress:
            progress(done / len(pages))
        def join(v):
            """Rows by vertical proximity (a new row when the centre jumps by more than
            half a typical word height), then left to right within each row."""
            if not v:
                return ""
            wh = float(np.median([x[3] for x in v if x[3] > 0] or [40]))
            rows = []
            for cy, cx, t, _ in sorted(v):
                if rows and cy - rows[-1][-1][0] <= 0.5 * wh:
                    rows[-1].append((cy, cx, t))
                else:
                    rows.append([(cy, cx, t)])
            return "\n".join("".join(t for _, _, t in sorted(r, key=lambda w: w[1])).strip() for r in rows).strip()
        return {k: join(v) for k, v in texts.items()}

    try:
        results = list(await asyncio.gather(*(one(p) for p in pages)))
        # pages Lens kept refusing: longer waits, then one crop at a time
        for wait in (20, 40, 80, 160):
            if not failed:
                break
            retry, failed[:] = list(failed), []
            await asyncio.sleep(wait)
            results += await asyncio.gather(*(one(p) for p in retry))
        if failed:
            singles = []
            for img, spans in failed:
                for k, y0, y1 in spans:
                    singles.append((img.crop((0, max(0, y0 - 10), img.width, min(img.height, y1 + 10))),
                                    [(k, min(10, y0), min(10, y0) + (y1 - y0))]))
            failed[:] = []
            results += await asyncio.gather(*(one(p) for p in singles))
            if failed:
                print(f"warning: Lens failed on {sum(len(sp) for _, sp in failed)} crops; left empty", flush=True)
    finally:
        await api.aclose()
    merged = {}
    for d in results:
        merged.update(d)
    return merged


def ocr_events(events, concurrency=8, progress=None, retry=True):
    pages = stitch([(k, e["image"], e.get("nlines", 1)) for k, e in enumerate(events)])
    texts = asyncio.run(_ocr_pages(pages, concurrency, progress))
    for k, e in enumerate(events):
        e["text"] = texts.get(k, "")
    if retry:
        # Lens sometimes skips a short line on a busy page: read empty/tiny readings again
        # on small pages (missing a line is worse than a few extra requests). Keep only a
        # longer result so the retry cannot shorten a correct line.
        need = [k for k, e in enumerate(events)
                if e["end"] - e["start"] >= 0.4
                and len(re.sub(r"\W", "", e.get("text", ""))) < 3]
        if need:
            small = stitch([(k, events[k]["image"], events[k].get("nlines", 1)) for k in need],
                           max_area=320_000)
            again = asyncio.run(_ocr_pages(small, concurrency))
            for k in need:
                better = again.get(k, "")
                if len(better) > len(events[k]["text"]):
                    events[k]["text"] = better
    return events


# ---------------------------------------------------------------- SRT

def _fmt(t):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


@lru_cache(maxsize=4096)
def _script(ch):
    """Script of a letter from its Unicode name ('LATIN', 'CYRILLIC', 'HANGUL', ...).
    Chinese characters and Japanese kana form one family, 'CJK'."""
    import unicodedata
    if not ch.isalpha():
        return None
    w = unicodedata.name(ch, "?").split()
    if w[0] in ("HALFWIDTH", "FULLWIDTH") and len(w) > 1:
        w = w[1:]                       # FULLWIDTH LATIN -> LATIN, HALFWIDTH KATAKANA -> KATAKANA
    return "CJK" if w[0] in ("CJK", "HIRAGANA", "KATAKANA", "IDEOGRAPHIC") else w[0]


def main_script(texts):
    """The script most of an episode's OCR text is in: the language of its subtitles."""
    from collections import Counter
    # each line votes for its own majority script: counting letters would favour
    # alphabets, where one word is several letters and a Chinese word one or two
    votes = Counter()
    for t in texts:
        for line in t.split("\n"):
            c = Counter(sc for ch in line if (sc := _script(ch)))
            if c:
                votes[c.most_common(1)[0][0]] += 1
    return votes.most_common(1)[0][0] if votes else None


def clean_text(t, main="CJK"):
    """main: the episode's script (main_script); noise is judged relative to it."""
    if "\n" in t:
        return "\n".join(x for x in (clean_text(l, main) for l in t.split("\n")) if x)
    t = re.sub(r"\s+", " ", t).strip()
    # Lens reads speaker brackets as part of the line; they are not in the audio.
    t = re.sub(r"^[【「『〔\[]+", "", t)
    t = re.sub(r"[】」』〕\]]+$", "", t)
    letters = [ch for ch in t if _script(ch)]
    scripts = {_script(ch) for ch in letters}
    if not letters:
        return ""                       # digits/punctuation only: noise
    # Lens reads noise as 1-2 stray letters of another script (Latin "Ly" beside Chinese)
    if len(letters) <= 2 and main not in scripts:
        return ""
    # real text: a letter of the episode's own script, or a word of 3+ letters
    if main not in scripts and not re.search(r"[^\W\d_]{3,}", t):
        return ""
    # a script that is neither the episode's, Latin nor Chinese/Japanese is a misread
    # (Cyrillic/Greek/Arabic letters in Chinese credits)
    if scripts - {main, "LATIN", "CJK"}:
        return ""
    bare = t.replace(" ", "")
    logo = sum(ch in "名侦偵探柯南河傾" for ch in bare)
    if len(bare) <= 3 and logo >= max(1, len(bare) - 1):   # (a 1-char line like 好 is not the logo)
        return ""                       # leftover pieces of the Conan channel logo
    if LOGO.match(bare) or "©" in t or re.search(r"小学館|読売テレビ|TMS\s*\d{4}", t):
        return ""
    return t


def _same_line(a, b, sim=0.55):
    """Two readings of one line: the stroke and plain detectors often emit a full line
    and a truncated/garbled copy at the same timestamp. Compare on letters only."""
    import difflib
    norm = lambda s: re.sub(r"\W", "", s)
    x, y = norm(a), norm(b)
    if not x or not y:
        return False
    if x in y or y in x:
        return True
    return difflib.SequenceMatcher(None, x, y).ratio() >= sim


def to_cues(events, main=None):
    main = main or main_script(e.get("text", "") for e in events)
    cues = []
    for e in events:
        t = clean_text(e.get("text", ""), main)
        if not t:
            continue
        p = cues[-1] if cues else None
        if p and e["start"] - p[1] <= 0.3 and (p[2] == t or t.startswith(p[2]) or p[2].startswith(t)):
            p[1] = e["end"]                  # flicker, or a line fading/typing in
            if len(t) > len(p[2]):
                p[2] = t
        elif p and abs(e["start"] - p[0]) <= 0.4 and _same_line(p[2], t):
            # overlapping events read the same line twice: keep the longer reading once
            p[1] = max(p[1], e["end"])
            if len(t) > len(p[2]):
                p[2] = t
        else:
            cues.append([e["start"], e["end"], t])
    return cues


DEDUP_SIM = 0.4        # similarity for two readings of one line
DEDUP_OVERLAP = False  # also require the two to overlap in time
DEDUP_SIM_APART = 0.5  # lines apart in time need more: 0.4 merged different lines (+0.2 R, +0.2 P)


def _dedup_cues(cues, window=2.0, sim=None):
    """Final pass over the merged cues: the two detectors (and event splits inside one)
    can each emit a full line and a shorter OCR reading a second or two apart. Keep the
    longer reading once; measured +4-5 points precision on the evaluation set with no
    recall loss. Similar lines spoken far apart are left alone."""
    import difflib
    norm = lambda s: re.sub(r"\W", "", s)
    out = []
    for c in cues:
        keep = True
        for o in out:
            if abs(c[0] - o[0]) > window:
                continue
            x, y = norm(c[2]), norm(o[2])
            if not x or not y:
                continue
            apart = min(c[1], o[1]) - max(c[0], o[0]) <= 0
            if DEDUP_OVERLAP and apart:
                continue
            ratio = difflib.SequenceMatcher(None, x, y).ratio()
            need = DEDUP_SIM_APART if apart else (sim or DEDUP_SIM)
            if (x in y or y in x or ratio >= need) and abs(len(x) - len(y)) <= max(4, 0.6 * max(len(x), len(y))):
                o[1] = max(o[1], c[1])
                if len(c[2]) > len(o[2]):
                    o[2] = c[2]
                keep = False
                break
        if keep:
            out.append(list(c))
    return out


REPEAT_LINES = True   # drop a line repeated from the previous cue (on-screen captions)


def _drop_repeated_lines(cues, gap=1.0):
    """A scoreboard or a name caption stays on screen across several lines of dialogue,
    and every cue then carries it again (雪ヶ丘北川第一 / 好可怕, 雪ヶ丘北川第一 / 那個…).
    In a cue of two or more lines, a line the previous cue already showed is dropped;
    the caption itself stays once."""
    out = []
    for c in cues:
        lines = c[2].split("\n")
        if out and len(lines) > 1 and c[0] - out[-1][1] <= gap:
            prev = {re.sub(r"\W", "", l) for l in out[-1][2].split("\n")}
            keep = [l for l in lines if re.sub(r"\W", "", l) not in prev]
            if keep and len(keep) < len(lines):
                c = [c[0], c[1], "\n".join(keep)]
        out.append(list(c))
    return out


def write_cues(cues, path):
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        for i, (s_, e_, t) in enumerate(cues, 1):
            f.write(f"{i}\n{_fmt(s_)} --> {_fmt(e_)}\n{t}\n\n")
    os.replace(tmp, path)
    return len(cues)


def to_srt(events, path):
    return write_cues(to_cues(events), path)


def merge_cues(a, b, sim=0.5):
    """Union of two readings of the same video. A line both found (overlapping in time,
    similar text) is kept once, as the longer reading; a line only one found is kept."""
    import difflib
    norm = lambda t: re.sub(r"\W", "", t)
    out = [list(c) for c in a]
    for c in b:
        dup = None
        for o in out:
            ov = min(o[1], c[1]) - max(o[0], c[0])
            if ov > 0.5 * min(o[1] - o[0], c[1] - c[0]):
                if difflib.SequenceMatcher(None, norm(o[2]), norm(c[2])).ratio() >= sim:
                    dup = o
                    break
        if dup is None:
            out.append(list(c))
        elif len(norm(c[2])) > len(norm(dup[2])):
            dup[0], dup[1], dup[2] = min(dup[0], c[0]), max(dup[1], c[1]), c[2]
    out.sort(key=lambda c: c[0])
    return out


def finish_cues(runs):
    """Cues from the OCR'd events of each detection mode."""
    main = main_script(e.get("text", "") for ev in runs for e in ev)
    cues = to_cues(runs[0], main)
    for ev in runs[1:]:
        cues = merge_cues(cues, to_cues(ev, main))
    cues = _dedup_cues(cues)
    return _drop_repeated_lines(cues) if REPEAT_LINES else cues


def detect_phase(video, crop=None, log=print, mode=None, ensemble=True):
    """Calibration + detection (CPU). crop/mode None = calibrate from the video itself.
    ensemble: detect with and without the stroke test and merge (each misses lines the
    other finds; measured on 14 shows). Both modes come from one decode."""
    t0 = time.time()
    line = None
    cal = None
    if crop is None or mode is None:
        cal = calibrate(video, log=lambda m: log(f"{os.path.basename(video)}: {m}"))
        crop = crop or cal["crop"]
        mode = mode or cal["mode"]
        line = cal.get("line_frac")
    base = mode.split("+")[0]
    modes = [base, base + "+stroke"] if ensemble else [mode]
    # The stroke test breaks on soft, low-res outlines: calibration already measured it.
    # When it collapses, the second detection mode only adds noise.
    if ensemble and cal and cal.get("scores"):
        sc = cal["scores"]
        if sc.get(base + "+stroke", 0) < 0.6 * sc.get(base, 0):
            modes = [base]
            log(f"{os.path.basename(video)}: skipping stroke pass (calibration score too low)")
    runs = detect_multi(video, crop, modes, line_frac=line)
    return {"video": video, "modes": modes, "runs": runs, "cal": cal, "t_detect": time.time() - t0}


def ocr_phase(st, srt_path, concurrency=8, log=print, dump=None):
    """OCR (network) + cues + SRT for the result of detect_phase."""
    t1 = time.time()
    runs, modes = st["runs"], st["modes"]
    ocr_events([e for ev in runs for e in ev], concurrency)
    if dump:                         # events + readings, for post-processing experiments
        import pickle
        with open(dump, "wb") as f:
            pickle.dump({"modes": modes, "runs": runs, "cal": st["cal"]}, f)
    n = write_cues(finish_cues(runs), srt_path)
    log(f"{os.path.basename(st['video'])}: {' + '.join(f'{m} {len(ev)}' for m, ev in zip(modes, runs))} events, "
        f"{n} lines; detect {st['t_detect']:.0f}s, ocr {time.time() - t1:.0f}s")
    return n


def process(video, srt_path, crop=None, concurrency=8, log=print, mode=None, ensemble=True, dump=None):
    return ocr_phase(detect_phase(video, crop, log, mode, ensemble), srt_path, concurrency, log, dump)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src"); ap.add_argument("out_dir")
    ap.add_argument("--crop", default="auto", help="L,R,T,B fractions or 'auto' (calibrate per video)")
    ap.add_argument("--mode", default="auto", choices=["auto", "light", "dark", "light+stroke", "dark+stroke"])
    ap.add_argument("--workers", type=int, default=3, help="episodes decoded in parallel")
    ap.add_argument("--concurrency", type=int, default=8, help="Lens requests in flight per episode")
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    crop = None if a.crop == "auto" else tuple(float(x) for x in a.crop.split(","))
    mode = None if a.mode == "auto" else a.mode
    os.makedirs(a.out_dir, exist_ok=True)
    vids = [a.src] if os.path.isfile(a.src) else [os.path.join(a.src, f) for f in sorted(os.listdir(a.src))
                                                  if f.lower().endswith((".mkv", ".mp4", ".avi", ".ts"))]
    only = {int(x) for x in a.only.split(",") if x}
    if only:
        vids = [v for v in vids if (m := re.match(r"(\d+)", os.path.basename(v))) and int(m.group(1)) in only]
    todo = [v for v in vids if not os.path.exists(os.path.join(a.out_dir, os.path.splitext(os.path.basename(v))[0] + ".srt"))]
    print(f"{len(todo)} of {len(vids)} videos to do", flush=True)

    def run(v):
        try:
            process(v, os.path.join(a.out_dir, os.path.splitext(os.path.basename(v))[0] + ".srt"),
                    crop, a.concurrency, log=lambda m: print(time.strftime("%H:%M:%S"), m, flush=True), mode=mode)
        except Exception as ex:
            print(time.strftime("%H:%M:%S"), "FAILED", os.path.basename(v), ex, flush=True)

    with cf.ThreadPoolExecutor(a.workers) as ex:
        list(ex.map(run, todo))


if __name__ == "__main__":
    main()
