"""Compact per-file audio signatures, used to work out which dub file(s) hold the
same episode as a reference file when the numbering differs."""
import hashlib
import os

import numpy as np

from .audio import decode
from .fingerprint import Fingerprint, FRAME_S

KEEP_MOD = 8   # keep 1/8 of the landmark hashes: plenty to identify an episode


def signature(x):
    """(hashes, times_s) of a subsample of landmark hashes, sorted by hash."""
    fp = Fingerprint(x)
    keep = (fp.h % KEEP_MOD) == 0
    h = fp.h[keep]
    t = (fp.ht[keep] * FRAME_S).astype(np.float32)
    o = np.argsort(h, kind="stable")
    return h[o], t[o]


def sig_path(cache_dir, path, stream):
    st = os.stat(path)
    key = f"{os.path.abspath(path)}|{st.st_size}|{st.st_mtime_ns}|{stream}|sig1"
    return os.path.join(cache_dir, "sig_" + hashlib.sha1(key.encode()).hexdigest()[:16] + ".npz")


def load_or_make(path, cache_dir, stream=0):
    sp = sig_path(cache_dir, path, stream)
    if os.path.exists(sp):
        d = np.load(sp)
        return d["h"], d["t"], float(d["dur"])
    x = decode(path, stream=stream)  # not cached: signatures are what we keep
    h, t = signature(x)
    os.makedirs(cache_dir, exist_ok=True)
    np.savez(sp + ".tmp.npz", h=h, t=t, dur=len(x) / 8000)
    os.replace(sp + ".tmp.npz", sp)
    return h, t, len(x) / 8000


def score(a, b, max_per_hash=4):
    """How much of b's content appears in a at a consistent offset (seconds of
    matching material, roughly). OP/ED shared by every episode only adds a little."""
    ha, ta = a[0], a[1]
    hb, tb = b[0], b[1]
    lo = np.searchsorted(ha, hb, "left")
    hi = np.searchsorted(ha, hb, "right")
    cnt = hi - lo
    ok = (cnt > 0) & (cnt <= max_per_hash)
    if not ok.any():
        return 0.0, 0.0
    lo, cnt, tb_ = lo[ok], cnt[ok], tb[ok]
    rep = np.repeat(np.arange(len(lo)), cnt)
    offs = np.arange(cnt.sum()) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    dt = ta[lo[rep] + offs] - tb_[rep]
    # offsets in 2 s bins; content survives cuts as a few strong bins
    bins = np.round(dt / 2.0).astype(np.int64)
    bins -= bins.min()
    hist = np.bincount(bins)
    top = np.sort(hist)[-6:]
    strong = top[top >= 8]
    return float(strong.sum()), float(np.median(dt[np.abs(bins - np.argmax(hist)) <= 1]))


def coverage(a, b, chunk=10.0, min_hits=12, max_per_hash=4, min_share=0.0):
    """Fraction of a's timeline (in `chunk`-second pieces) where b's audio matches at a
    consistent offset. Shared OP/ED music covers ~10-15% of an episode; the same episode
    covers most of it even with a different voice track. Returns (coverage, median offset)."""
    ha, ta, dura = a[0], a[1], a[2]
    hb, tb = b[0], b[1]
    lo = np.searchsorted(ha, hb, "left")
    hi = np.searchsorted(ha, hb, "right")
    cnt = hi - lo
    ok = (cnt > 0) & (cnt <= max_per_hash)
    if not ok.any():
        return 0.0, 0.0
    lo, cnt, tb_ = lo[ok], cnt[ok], tb[ok]
    rep = np.repeat(np.arange(len(lo)), cnt)
    offs = np.arange(cnt.sum()) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    t_a = ta[lo[rep] + offs]
    dt = t_a - tb_[rep]
    ch = (t_a // chunk).astype(np.int64)
    db = np.round(dt / 2.0).astype(np.int64)
    key = ch * 100000 + (db - db.min())
    u, c = np.unique(key, return_counts=True)
    uc = u // 100000
    tot = np.bincount(ch - ch.min())           # all matches per chunk (random ones included)
    share = c / np.maximum(1, tot[uc - ch.min()])
    good = uc[(c >= min_hits) & (share >= min_share)]
    n_chunks = max(1, int(np.ceil(dura / chunk)))
    cov = len(np.unique(good)) / n_chunks
    strong = np.isin(ch, good)
    return float(cov), float(np.median(dt[strong])) if strong.any() else 0.0
