"""Third pass: fill stretches of the episode that no segment covers when the dub does
have them. The fingerprint pass sometimes loses the thread mid-episode (Conan 0092
Mainland: a 7 s segment placed 570 s too late, and the 9.5 minutes after it left on
Japanese fill). Each hole is tried with the offsets used nearby and with a local
re-alignment of just that stretch; a candidate is kept only where the audio measures
as matching, so content the dub release does not have (cold opens, a shortened
opening, previews) stays a hole."""
import copy

import numpy as np

from .align import Segment, align
from .audio import ANALYSIS_SR
from . import refine, verify

MIN_HOLE = 20.0     # s
REACH = 900.0       # s: neighbouring segments whose offsets are tried
MIN_GOOD = 0.35     # share of 1 s windows in the hole that must agree
MAX_BAD = 0.15      # agreeing windows that are off, relative to good ones
MAX_KEEP_MS = 35.0  # worst residual a repaired mapping may have


def holes(m, min_len=MIN_HOLE):
    spans = sorted((s.ref_start, s.ref_end) for s in m.segments)
    out, t = [], 0.0
    for a, b in spans:
        if a - t >= min_len:
            out.append((t, a))
        t = max(t, b)
    if m.ref_duration - t >= min_len:
        out.append((t, m.ref_duration))
    return out


def _filler(m, off, h0, h1, dub_len):
    """Segment covering ref [h0, h1] with offset off, clipped to the dub's extent."""
    sp = m.speed
    d0, d1 = (h0 - off) / sp, (h1 - off) / sp
    if d0 < 0:
        h0, d0 = off, 0.0
    if d1 > dub_len:
        h1, d1 = sp * dub_len + off, dub_len
    if h1 - h0 < 5.0:
        return None
    return Segment(dub_start=d0, dub_end=d1, offset=off, votes=0, ref_start=h0, ref_end=h1)


def _local_offsets(ref, dub, m, h0, h1, near, sr):
    """Offsets found by aligning just the hole against the dub stretch it should be in."""
    sp = m.speed
    if not near:
        return []
    lo = max(0.0, min((h0 - o) / sp for o in near) - 60)
    hi = min(len(dub) / sr, max((h1 - o) / sp for o in near) + 60)
    if hi - lo < 10:
        return []
    r0, r1 = max(0.0, h0 - 5), min(len(ref) / sr, h1 + 5)
    try:
        lm = align(ref[int(r0 * sr):int(r1 * sr)], dub[int(lo * sr):int(hi * sr)], speed_candidates=[sp])
    except Exception:
        return []
    # local: ref - r0 = sp * (dub - lo) + o  ->  ref = sp * dub + (o - sp * lo + r0)
    return [s.offset - sp * lo + r0 for s in lm.segments if s.ref_end - s.ref_start >= 5]


CHUNK = 30.0        # s: a hole is filled piece by piece (edits inside it change the offset)


def fill_holes(ref, dub, mapping, progress=None, sr=ANALYSIS_SR, min_hole=MIN_HOLE, passes=3):
    """Returns (mapping, filled) where filled lists (ref_start, ref_end, offset). Repeats
    while it helps: offsets found in one pass and smaller holes make the next one work."""
    m, filled = mapping, []
    for _ in range(passes):
        m, f = _fill_once(ref, dub, m, progress, sr, min_hole)
        if not f:
            break
        filled += f
    return m, filled


def _fill_once(ref, dub, mapping, progress=None, sr=ANALYSIS_SR, min_hole=MIN_HOLE):
    m = copy.deepcopy(mapping)
    dub_len = len(dub) / sr
    new = []
    for h0, h1 in holes(m, min_hole):
        near = sorted({round(s.offset, 3) for s in m.segments
                       if s.ref_start < h1 + REACH and s.ref_end > h0 - REACH})
        cands = sorted(set(near) | {round(o, 3) for o in _local_offsets(ref, dub, m, h0, h1, near, sr)})
        n = max(1, int(round((h1 - h0) / CHUNK)))
        edges = np.linspace(h0, h1, n + 1)
        picks = []
        for c0, c1 in zip(edges[:-1], edges[1:]):
            n_win = max(1.0, (c1 - c0) - 4.0)        # 4 s windows, 1 s hop
            best = None
            for off in cands:
                seg = _filler(m, off, c0, c1, dub_len)
                if seg is None:
                    continue
                trial = copy.deepcopy(m)
                trial.segments.append(seg)
                good, bad = refine._quality(ref, dub, trial, seg.ref_start, seg.ref_end, sr)
                if good >= MIN_GOOD * n_win and bad <= MAX_BAD * good and (best is None or good - 3 * bad > best[0]):
                    best = (good - 3 * bad, off)
            picks.append([c0, c1, best[1] if best else None])
        # quiet chunks (few measurable windows) between two chunks filled with the same
        # offset are the same continuous stretch: bridge them unless the audio contradicts it
        k = 0
        while k < len(picks):
            if picks[k][2] is not None:
                k += 1
                continue
            j = k
            while j < len(picks) and picks[j][2] is None:
                j += 1
            a = picks[k - 1][2] if k > 0 else None
            b = picks[j][2] if j < len(picks) else None
            if a is not None and b is not None and abs(a - b) <= 0.02:
                ok = True
                for c in picks[k:j]:
                    seg = _filler(m, a, c[0], c[1], dub_len)
                    if seg is None:
                        ok = False
                        break
                    trial = copy.deepcopy(m)
                    trial.segments.append(seg)
                    good, bad = refine._quality(ref, dub, trial, seg.ref_start, seg.ref_end, sr)
                    if bad > max(1, 0.25 * good):
                        ok = False
                        break
                if ok:
                    for c in picks[k:j]:
                        c[2] = a
            k = j
        # neighbouring chunks with the same offset become one segment
        run = None
        for c0, c1, off in picks + [(h1, h1, None)]:
            if run and off == run[2] and abs(c0 - run[1]) < 1e-6:
                run[1] = c1
                continue
            if run and run[2] is not None:
                seg = _filler(m, run[2], run[0], run[1], dub_len)
                if seg is not None:
                    new.append(seg)
            run = [c0, c1, off]
    filled = [(round(s.ref_start, 1), round(s.ref_end, 1), round(s.offset, 3)) for s in new]
    if new:
        m.segments = sorted(m.segments + new, key=lambda s: s.ref_start)
        if progress:
            for f in filled:
                progress(f"repair: filled {f[0]:.1f}-{f[1]:.1f}s with offset {f[2]:.3f}")
        m = refine.reassign(ref, dub, m, progress=progress, sr=sr)
        m = refine.correct(ref, dub, m, progress=progress, sr=sr)
    return m, filled


def safe_fill(ref, dub, mapping, progress=None, sr=ANALYSIS_SR):
    """fill_holes, kept only when the whole episode verifies no worse: no new window over
    50 ms and the worst residual at most 5 ms higher or within MAX_KEEP_MS. Otherwise the
    original mapping."""
    m2, filled = fill_holes(ref, dub, mapping, progress=progress, sr=sr)
    if not filled:
        return mapping
    v0, v1 = verify.report(ref, dub, mapping, sr), verify.report(ref, dub, m2, sr)
    # the worst residual may rise with many more windows measured, but must stay within
    # what synced episodes normally show (20-30 ms; > 50 ms counts as off)
    worse = (v1.get("over_50ms", 0) > v0.get("over_50ms", 0)
             or v1.get("max_ms", 0) > max(v0.get("max_ms", 0) + 5, MAX_KEEP_MS))
    if progress:
        progress(f"repair: {'rejected' if worse else 'kept'} (max {v0.get('max_ms', 0):.0f} -> {v1.get('max_ms', 0):.0f} ms, "
                 f"over 50 ms {v0.get('over_50ms', 0)} -> {v1.get('over_50ms', 0)}, "
                 f"coverage {v0['coverage']:.3f} -> {v1['coverage']:.3f})")
    return mapping if worse else m2
