"""Second pass: find stretches where the placed dub is consistently off (small
trims the fingerprint pass missed) and split them into their own segments."""
import copy

import numpy as np

from .align import Segment
from .audio import ANALYSIS_SR
from . import verify


def _phat_near(a, b, halfwidth):
    """Peak GCC-PHAT value of (a, b) within +-halfwidth samples of zero lag. The PHAT
    peak is ~1 sample wide, so reading exactly lag 0 misses it whenever the offset is
    a few ms off; the neighbourhood max does not."""
    n = len(a) + len(b)
    nfft = 1 << (n - 1).bit_length()
    R = np.fft.rfft(a, nfft) * np.conj(np.fft.rfft(b, nfft))
    R /= np.abs(R) + 1e-12
    cc = np.fft.irfft(R, nfft)
    return float(max(cc[:halfwidth + 1].max(), cc[-halfwidth:].max()))


def _best_cut(ref, dub, speed, off_a, off_b, lo, hi, sr=ANALYSIS_SR):
    """Ref time in [lo, hi] where content switches from offset off_a to off_b."""
    if hi - lo < 0.5:
        return 0.5 * (lo + hi)
    W, H = int(1.0 * sr), int(0.1 * sr)
    t_idx = np.arange(int(lo * sr), int(hi * sr) - W, H)
    if len(t_idx) < 2:
        return 0.5 * (lo + hi)
    diffs = []
    for st in t_idx:
        r = ref[st:st + W]
        vals = []
        for off in (off_a, off_b):
            d0 = (st / sr - off) / speed * sr
            d = verify.lin(dub, d0 + np.arange(W) / speed)
            vals.append(_phat_near(r, d, int(0.005 * sr)))
        diffs.append(vals[0] - vals[1])
    c = np.cumsum(diffs)
    k = int(np.argmax(c))
    return (t_idx[k] + W / 2 + H / 2) / sr


def _quality(ref, dub, m, t0, t1, sr=ANALYSIS_SR):
    """(#windows that agree with a neighbour at ~0 lag, #agreeing windows that are off)."""
    t0, t1 = max(0.0, t0), min(len(ref) / sr, t1)
    placed, covered = verify.place(dub, m, len(ref), sr, t0, t1)
    i0, i1 = int(t0 * sr), int(t1 * sr)
    c, lag, sh, ok = verify.local_offsets(ref[i0:i1], placed[i0:i1], covered[i0:i1],
                                          win=4.0, hop=1.0, search=0.6, sr=sr)
    cons = verify.consistent(lag, 0.010, gap=4, radius=12) | ok
    good = int((cons & (np.abs(lag) <= 0.025)).sum())
    bad = int((cons & (np.abs(lag) > 0.025)).sum())
    return good, bad


def correct(ref, dub, mapping, min_err=0.030, max_iter=5, progress=None, sr=ANALYSIS_SR, fraction=None):
    m = copy.deepcopy(mapping)
    for it in range(max_iter):
        if fraction:
            fraction(it / max_iter)
        placed, covered = verify.place(dub, m, len(ref), sr)
        c, lag, sh, ok = verify.local_offsets(ref, placed, covered, search=0.6, sr=sr,
                                              boundaries=verify.boundaries_of(m))
        # loose here: every candidate still has to pass the dense _quality check
        cons = verify.consistent(lag, min_support=2)
        bad = (cons | ok) & (np.abs(lag) > min_err)
        runs = []
        bi = np.flatnonzero(bad)
        k = 0
        while k < len(bi):
            j = k
            while (j + 1 < len(bi) and
                   ((c[bi[j + 1]] - c[bi[j]] <= 7.0 and abs(lag[bi[j + 1]] - lag[bi[k]]) < 0.02) or
                    (c[bi[j + 1]] - c[bi[j]] <= 12.5 and abs(lag[bi[j + 1]] - lag[bi[k]]) < 0.012))):
                j += 1
            if j > k or sh[bi[k]] >= 3.0:  # two agreeing windows, or one very sharp one
                runs.append((bi[k], bi[j]))
            k = j + 1
        if not runs:
            break
        changed = False
        for (i, j) in runs:
            L = float(np.median(lag[i:j + 1]))
            r0, r1 = c[i] - 3.0, c[j] + 3.0  # window centres +- half window
            seg = next((s for s in m.segments if s.ref_start <= c[i] <= s.ref_end), None)
            if seg is None:
                if progress:
                    progress(f"refine: skipped {r0:.1f}-{r1:.1f}s (no segment)")
                continue
            new_off = seg.offset - L
            # refine edges: switch region is within one hop of the run edges
            a0 = max(seg.ref_start, r0 - 3.0)
            a1 = min(seg.ref_end, r0 + 3.0)
            b0 = max(seg.ref_start, r1 - 3.0)
            b1 = min(seg.ref_end, r1 + 3.0)
            start = seg.ref_start if r0 - 3.0 <= seg.ref_start + 0.5 else _best_cut(ref, dub, m.speed, seg.offset, new_off, a0, a1, sr)
            end = seg.ref_end if r1 + 3.0 >= seg.ref_end - 0.5 else _best_cut(ref, dub, m.speed, new_off, seg.offset, b0, b1, sr)
            if end - start < 1.0:
                if progress:
                    progress(f"refine: skipped {r0:.1f}-{r1:.1f}s (cut search collapsed: {start:.1f}-{end:.1f})")
                continue
            pieces = []
            if start - seg.ref_start > 0.2:
                pieces.append((seg.ref_start, start, seg.offset))
            pieces.append((start, end, new_off))
            if seg.ref_end - end > 0.2:
                pieces.append((end, seg.ref_end, seg.offset))
            new_segs = []
            for (rs, re_, off) in pieces:
                s = Segment((rs - off) / m.speed, (re_ - off) / m.speed, off, seg.votes,
                            rs, re_, seg.gcc_windows, seg.gcc_spread_ms)
                new_segs.append(s)
            k = m.segments.index(seg)
            trial = copy.deepcopy(m)
            trial.segments[k:k + 1] = new_segs
            before = _quality(ref, dub, m, start - 6, end + 6, sr)
            after = _quality(ref, dub, trial, start - 6, end + 6, sr)
            better = (after[0] > before[0] and after[1] <= before[1]) or \
                     (after[0] >= before[0] and after[1] < before[1])
            if not better:
                if progress:
                    progress(f"refine: rejected {start:.1f}-{end:.1f}s ({-L * 1000:+.0f} ms) good/bad {before}->{after}")
                continue
            m = trial
            changed = True
            if progress:
                progress(f"refine: {start:.1f}-{end:.1f}s corrected by {-L * 1000:+.0f} ms")
        # remove dub overlaps created by moved edges (dub ranges must not double-use audio
        # is fine; ref ranges are already disjoint by construction)
        if not changed:
            break
    m = reassign(ref, dub, m, progress, sr)
    from .finecheck import adjust_cuts
    m = adjust_cuts(ref, dub, m, progress, sr=sr)
    return m


def _merge_equal(m, tol=0.003):
    out = []
    for s in sorted(m.segments, key=lambda x: x.ref_start):
        if out and abs(out[-1].offset - s.offset) < tol and s.ref_start - out[-1].ref_end < 0.05:
            a = out[-1]
            a.ref_end = s.ref_end
            a.dub_end = s.dub_end
            a.votes += s.votes
        else:
            out.append(s)
    m.segments = out
    return m


def reassign(ref, dub, m, progress=None, sr=ANALYSIS_SR, reach=120.0):
    """Give each segment a neighbour's offset when that measures better (edits often
    return to an offset already used nearby), then merge equal neighbours."""
    m = copy.deepcopy(m)
    for k in range(len(m.segments)):
        seg = m.segments[k]
        if seg.ref_end - seg.ref_start < 2.0:
            continue
        cands = sorted({round(o.offset, 4) for o in m.segments
                        if o is not seg and abs(o.offset - seg.offset) > 0.02
                        and o.ref_start < seg.ref_end + reach and o.ref_end > seg.ref_start - reach})
        if not cands:
            continue
        base = _quality(ref, dub, m, seg.ref_start, seg.ref_end, sr)
        best, best_q = None, base
        for off in cands:
            trial = copy.deepcopy(m)
            t = trial.segments[k]
            t.offset = off
            t.dub_start = (t.ref_start - off) / trial.speed
            t.dub_end = (t.ref_end - off) / trial.speed
            q = _quality(ref, dub, trial, seg.ref_start, seg.ref_end, sr)
            if q[0] > best_q[0] and q[1] <= best_q[1]:
                best, best_q = trial, q
        if best is not None:
            if progress:
                progress(f"refine: {seg.ref_start:.1f}-{seg.ref_end:.1f}s takes neighbour offset "
                         f"{best.segments[k].offset:.4f} (was {seg.offset:.4f}) good/bad {base}->{best_q}")
            m = best
    return _merge_equal(m)


def prefer_continuity(ref, dub, m, progress=None, sr=ANALYSIS_SR, max_len=90.0, near=1.0, keep=0.85):
    """Repeated audio (an opening replayed under the sponsor card, a recap) matches in two
    places of the dub. A short segment whose offset jumps away from both neighbours, while
    those two agree, takes the neighbours' offset when that fits nearly as well: the first,
    continuous use of the audio, not its later repeat (which leaves a hole behind it)."""
    m = copy.deepcopy(m)
    segs = sorted(m.segments, key=lambda x: x.ref_start)
    m.segments = segs
    changed = False
    for k in range(1, len(segs) - 1):
        p_, s_, n_ = segs[k - 1], segs[k], segs[k + 1]
        if s_.ref_end - s_.ref_start > max_len or abs(p_.offset - n_.offset) > near:
            continue
        if min(abs(s_.offset - p_.offset), abs(s_.offset - n_.offset)) <= near:
            continue
        base = _quality(ref, dub, m, s_.ref_start, s_.ref_end, sr)
        best = None
        for off in (p_.offset, n_.offset):
            trial = copy.deepcopy(m)
            t = trial.segments[k]
            t.offset = off
            t.dub_start = (t.ref_start - off) / trial.speed
            t.dub_end = (t.ref_end - off) / trial.speed
            if t.dub_start < 0 or t.dub_end > len(dub) / sr:
                continue
            q = _quality(ref, dub, trial, s_.ref_start, s_.ref_end, sr)
            if q[0] >= keep * base[0] and q[1] <= base[1] + 1 and (best is None or q[0] > best[1][0]):
                best = (trial, q)
        if best is not None:
            if progress:
                progress(f"refine: {s_.ref_start:.1f}-{s_.ref_end:.1f}s keeps the neighbours' offset "
                         f"{best[0].segments[k].offset:.3f} (was {s_.offset:.3f}, repeated audio) "
                         f"good/bad {base}->{best[1]}")
            m = best[0]
            segs = m.segments
            changed = True
    return _merge_equal(m) if changed else m
