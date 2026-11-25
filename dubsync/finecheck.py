"""Fine-scale check at the cuts between segments: 0.75 s profiles every 50 ms to find
where the content really switches offset, and 1.5 s residual windows on each side.
The coarse check (6 s windows) cannot see a cut placed a fraction of a second wrong."""
import copy

import numpy as np

from .audio import ANALYSIS_SR
from . import verify

FINE_WIN, FINE_HOP = 1.5, 0.25


def _phat_near(a, b, halfwidth):
    n = len(a) + len(b)
    nfft = 1 << (n - 1).bit_length()
    R = np.fft.rfft(a, nfft) * np.conj(np.fft.rfft(b, nfft))
    R /= np.abs(R) + 1e-12
    cc = np.fft.irfft(R, nfft)
    return float(max(cc[:halfwidth + 1].max(), cc[-halfwidth:].max()))


def _dub_at(dub, speed, off, st, W, sr):
    return verify.lin(dub, (st / sr - off) / speed * sr + np.arange(W) / speed)


def cut_profile(ref, dub, speed, off_a, off_b, lo, hi, sr=ANALYSIS_SR, W=0.75, H=0.05):
    """Window centres and (match with off_a) - (match with off_b) over [lo, hi]."""
    Wn, Hn = int(W * sr), int(H * sr)
    st = np.arange(int(lo * sr), int(hi * sr) - Wn, Hn)
    hw = int(0.005 * sr)
    d = []
    for s in st:
        r = ref[s:s + Wn]
        d.append(_phat_near(r, _dub_at(dub, speed, off_a, s, Wn, sr), hw)
                 - _phat_near(r, _dub_at(dub, speed, off_b, s, Wn, sr), hw))
    return (st + Wn / 2) / sr, np.array(d)


def contiguous_cuts(m, tol=0.1):
    segs = sorted(m.segments, key=lambda s: s.ref_start)
    return [(i, segs) for i in range(len(segs) - 1) if abs(segs[i + 1].ref_start - segs[i].ref_end) < tol]


def _fine_quality(ref, dub, m, t0, t1, sr=ANALYSIS_SR):
    t0, t1 = max(0.0, t0), min(len(ref) / sr, t1)
    placed, covered = verify.place(dub, m, len(ref), sr, t0, t1)
    i0, i1 = int(t0 * sr), int(t1 * sr)
    bnd = [b - t0 for b in verify.boundaries_of(m) if t0 < b < t1]
    c, lag, sh, ok = verify.local_offsets(ref[i0:i1], placed[i0:i1], covered[i0:i1], win=FINE_WIN,
                                          hop=FINE_HOP, search=0.4, sr=sr, boundaries=bnd)
    trusted = sh >= 2.0
    return int((trusted & (np.abs(lag) <= 0.02)).sum()), int((trusted & (np.abs(lag) > 0.04)).sum())


def _set_cut(m, segs, i, t):
    a, b = segs[i], segs[i + 1]
    a.ref_end = b.ref_start = t
    a.dub_end = (t - a.offset) / m.speed
    b.dub_start = (t - b.offset) / m.speed


def best_cut(ref, dub, m, segs, i, span=3.0, sr=ANALYSIS_SR):
    a, b = segs[i], segs[i + 1]
    cut = a.ref_end
    lo, hi = max(a.ref_start, cut - span), min(b.ref_end, cut + span)
    t, d = cut_profile(ref, dub, m.speed, a.offset, b.offset, lo, hi, sr)
    if len(d) < 4:
        return cut, 0.0
    C = np.cumsum(d)
    k = int(np.argmax(C))
    best = t[k] + 0.025
    cur = int(np.clip(np.searchsorted(t, cut) - 1, 0, len(C) - 1))
    return float(best), float(C[k] - C[cur])


def adjust_cuts(ref, dub, m, progress=None, min_move=0.04, sr=ANALYSIS_SR):
    """Move each cut between contiguous segments to where the content switches,
    keeping the move only if fine windows around it measure better."""
    m = copy.deepcopy(m)
    for i, _ in contiguous_cuts(m):
      for _step in range(6):  # the true cut can lie beyond one search span: follow it
        segs = sorted(m.segments, key=lambda s: s.ref_start)
        cut = segs[i].ref_end
        best, gain = best_cut(ref, dub, m, segs, i, sr=sr)
        if abs(best - cut) < min_move:
            break
        before = _fine_quality(ref, dub, m, cut - 3, cut + 3, sr)
        trial = copy.deepcopy(m)
        tsegs = sorted(trial.segments, key=lambda s: s.ref_start)
        _set_cut(trial, tsegs, i, best)
        after = _fine_quality(ref, dub, trial, cut - 3, cut + 3, sr)
        better = (after[1] < before[1] and after[0] >= before[0] - 1) or \
                 (after[0] >= before[0] + 2 and after[1] <= before[1])
        if progress:
            progress(f"cut {cut:.2f}s -> {best:.2f}s ({(best - cut) * 1000:+.0f} ms) "
                     f"{'moved' if better else 'kept'} good/bad {before}->{after}")
        if not better:
            break
        m = trial
    return m


def report(ref, dub, m, sr=ANALYSIS_SR):
    """Per cut: where the content switches vs where the cut is, and the fine residual on
    each side. A cut fails when it is >50 ms off and moving it would measure better."""
    out = []
    for i, segs in contiguous_cuts(m):
        cut = segs[i].ref_end
        best, gain = best_cut(ref, dub, m, segs, i, sr=sr)
        q_now = _fine_quality(ref, dub, m, cut - 3, cut + 3, sr)
        err = best - cut
        confident = False
        if abs(err) > 0.05:
            trial = copy.deepcopy(m)
            _set_cut(trial, sorted(trial.segments, key=lambda s: s.ref_start), i, best)
            q_alt = _fine_quality(ref, dub, trial, cut - 3, cut + 3, sr)
            confident = q_alt[1] < q_now[1] or q_alt[0] >= q_now[0] + 2
        out.append({"t": cut, "error_ms": err * 1000 if confident else 0.0, "confirmed": confident,
                    "unconfirmed_estimate_ms": 0.0 if confident else err * 1000, "fine_good": q_now[0], "fine_bad": q_now[1],
                    "jump_ms": (segs[i + 1].offset - segs[i].offset) * 1000,
                    # a misplaced cut only matters when the two offsets differ by >50 ms;
                    # otherwise even the wrong side is within tolerance
                    "fail": bool(abs(err) > 0.05 and confident
                                 and abs(segs[i + 1].offset - segs[i].offset) > 0.05)})
    return out
