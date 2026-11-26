"""Find the piecewise-linear map  ref_time = s * dub_time + b_k  between a dub
recording and the reference (Japanese) audio.

s is shared by the whole episode (frame-rate difference); each segment k has its
own offset b_k (cuts, commercial breaks, different intros)."""
from dataclasses import dataclass, field, asdict
from fractions import Fraction

import numpy as np
from scipy.signal import resample_poly

from .audio import ANALYSIS_SR
from .fingerprint import Fingerprint, match, FRAME_S

# dub_duration / ref_duration candidates (same content)
_DEBUG = False
SPEED_CANDIDATES = [1.0, 1001 / 1000, 1000 / 1001, 24 / 25, 25 / 24,
                    23.976 / 25, 25 / 23.976, 24 / 23.976, 23.976 / 24]


@dataclass
class Segment:
    dub_start: float     # seconds, original dub timeline
    dub_end: float
    offset: float        # ref = speed * dub + offset
    votes: int = 0
    ref_start: float = 0.0
    ref_end: float = 0.0
    gcc_windows: int = 0        # windows that agreed in the sample-level refinement
    gcc_spread_ms: float = float("nan")  # their median absolute deviation


@dataclass
class Mapping:
    speed: float                 # ref = speed * dub + offset_k
    pitch_mode: str              # "resample" (pitch changed with speed) or "stretch"
    segments: list = field(default_factory=list)
    ref_duration: float = 0.0
    dub_duration: float = 0.0
    confidence: float = 0.0

    def to_dict(self):
        d = asdict(self)
        return d

    @staticmethod
    def from_dict(d):
        m = Mapping(d["speed"], d["pitch_mode"], [Segment(**s) for s in d["segments"]],
                    d.get("ref_duration", 0), d.get("dub_duration", 0), d.get("confidence", 0))
        return m

    def dub_to_ref(self, t):
        """Map dub time(s) to ref time; NaN where the dub moment is not used."""
        t = np.asarray(t, float)
        out = np.full(t.shape, np.nan)
        for s in self.segments:
            m = (t >= s.dub_start) & (t < s.dub_end)
            out[m] = self.speed * t[m] + s.offset
        return out

    def dub_to_ref_nearest(self, t):
        """Like dub_to_ref but times between segments use the nearest segment."""
        t = np.asarray(t, float)
        if not self.segments:
            return t.copy()
        segs = self.segments
        out = np.empty(t.shape)
        for i, x in np.ndenumerate(t):
            best, bd = segs[0], np.inf
            for s in segs:
                d = 0 if s.dub_start <= x < s.dub_end else min(abs(x - s.dub_start), abs(x - s.dub_end))
                if d < bd:
                    best, bd = s, d
            out[i] = self.speed * x + best.offset
        return out


def _resample(x, ratio):
    """Return x played 1/ratio times as long (ratio = dub/ref duration)."""
    if abs(ratio - 1) < 1e-9:
        return x
    fr = Fraction(1 / ratio).limit_denominator(1000)
    return resample_poly(x, fr.numerator, fr.denominator).astype(np.float32)


def _concentration(td, tr, slope, bins=1):
    o = np.round((tr - slope * td) / bins).astype(np.int64)
    o -= o.min()
    h = np.bincount(o)
    hs = h[:-1] + h[1:] if len(h) > 1 else h
    return float(np.sort(hs)[-20:].sum())


def _candidate_offsets(td, tr, slope, max_cands=60):
    o = tr - slope * td
    lo = np.floor(o.min()) - 2
    h = np.bincount(np.round(o - lo).astype(np.int64))
    hs = np.convolve(h, [1, 1, 1], "same")
    bg = max(np.median(hs[hs > 0]) if np.any(hs > 0) else 1, 1)
    thr = max(10, bg + 6 * np.sqrt(bg))
    cands = []
    order = np.argsort(-hs)
    taken = np.zeros(len(hs), bool)
    for i in order:
        if hs[i] < thr or len(cands) >= max_cands:
            break
        if taken[max(0, i - 4):i + 5].any():
            continue
        taken[i] = True
        cands.append(i + lo)
    return np.array(cands, float)


def _viterbi(td, tr, slope, cands, n_frames, win=125, tol=2.5, null_score=4.5, switch=25.0):
    """Assign each dub window an offset candidate (or null)."""
    nw = int(np.ceil(n_frames / win)) + 1
    K = len(cands)
    E = np.zeros((nw, K + 1))
    o = tr - slope * td
    w = (td // win).astype(np.int64)
    for k, c in enumerate(cands):
        m = np.abs(o - c) <= tol
        E[:, k] = np.bincount(w[m], minlength=nw)[:nw]
    E = np.log1p(E) * 4  # diminishing returns, keeps sparse segments alive
    E[:, K] = null_score
    score = E[0].copy()
    back = np.zeros((nw, K + 1), np.int64)
    for i in range(1, nw):
        best_prev = np.argmax(score)
        stay = score
        jump = score[best_prev] - switch
        choose_jump = jump > stay
        back[i] = np.where(choose_jump, best_prev, np.arange(K + 1))
        score = np.maximum(stay, jump) + E[i]
    path = np.zeros(nw, np.int64)
    path[-1] = np.argmax(score)
    for i in range(nw - 1, 0, -1):
        path[i - 1] = back[i, path[i]]
    return path, win


def _frame_similarity(Sd, Sr, td_frames, tr_frames):
    """Correlation between dub and ref spectral frames (low/mid bands, mean removed)."""
    ok = (tr_frames >= 0) & (tr_frames < len(Sr)) & (td_frames >= 0) & (td_frames < len(Sd))
    out = np.full(len(td_frames), np.nan)
    if not ok.any():
        return out
    a = Sd[td_frames[ok], 4:160]
    b = Sr[tr_frames[ok], 4:160]
    a = a - a.mean(1, keepdims=True)
    b = b - b.mean(1, keepdims=True)
    out[ok] = (a * b).sum(1) / (np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1) + 1e-9)
    return out


def _gcc_offset(a, b, max_lag):
    """Lag (samples) that best aligns b to a (b[n] ~ a[n+lag]), with peak sharpness."""
    n = len(a) + len(b)
    nfft = 1 << (n - 1).bit_length()
    A = np.fft.rfft(a, nfft)
    B = np.fft.rfft(b, nfft)
    R = A * np.conj(B)
    R /= np.abs(R) + 1e-12
    cc = np.fft.irfft(R, nfft)
    cc = np.concatenate([cc[-max_lag:], cc[:max_lag + 1]])
    i = int(np.argmax(cc))
    pk = cc[i]
    # sub-sample parabolic interpolation
    frac = 0.0
    if 0 < i < len(cc) - 1:
        y0, y1, y2 = cc[i - 1], cc[i], cc[i + 1]
        den = y0 - 2 * y1 + y2
        if den != 0:
            frac = 0.5 * (y0 - y2) / den
    mask = np.ones(len(cc), bool)
    mask[max(0, i - 40):i + 41] = False
    second = cc[mask].max() if mask.any() else 0
    return (i - max_lag) + frac, float(pk / (abs(second) + 1e-9))


def _log(cb, msg):
    if cb:
        cb(msg)


def align(ref_audio, dub_audio, progress=None, speed_candidates=None, fraction=None):
    """ref_audio, dub_audio: mono float32 at ANALYSIS_SR. Returns Mapping.
    fraction(f): how far along (0..1), for a progress bar."""
    sr = ANALYSIS_SR
    frac = fraction or (lambda f: None)
    _log(progress, "fingerprinting reference")
    fr = Fingerprint(ref_audio)
    frac(0.05)
    cands = speed_candidates or SPEED_CANDIDATES
    n_try = sum(1 if abs(r - 1) < 0.003 else 2 for r in cands)
    done = 0

    # 1. coarse speed / pitch-mode search
    best = None
    tried = []
    for ratio in cands:
        modes = ["resample"] if abs(ratio - 1) < 0.003 else ["resample", "stretch"]
        for mode in modes:
            if mode == "resample":
                fd = Fingerprint(_resample(dub_audio, ratio))
            else:
                fd = Fingerprint(dub_audio, hop_scale=ratio)
            td, tr = match(fr, fd)
            done += 1
            frac(0.05 + 0.64 * done / n_try)
            if len(td) == 0:
                continue
            sc = _concentration(td, tr, 1.0)
            tried.append((ratio, mode, sc))
            _log(progress, f"speed {ratio:.5f} {mode}: score {sc:.0f}")
            if best is None or sc > best[0]:
                best = (sc, ratio, mode, fd, td, tr)
    if best is None:
        raise RuntimeError("no fingerprint matches between dub and reference")
    _, ratio, mode, fd, td, tr = best
    td = td.astype(float)
    tr = tr.astype(float)

    # 2. fine residual slope (drift not covered by the nominal ratios)
    slopes = 1 + np.linspace(-0.004, 0.004, 801)
    scores = np.empty(len(slopes))
    for k_s, s_ in enumerate(slopes):
        scores[k_s] = _concentration(td, tr, s_)
        if k_s % 40 == 0:
            frac(0.7 + 0.14 * k_s / len(slopes))
    a = slopes[int(np.argmax(scores))]
    fine = a + np.linspace(-1e-5, 1e-5, 41)
    a = fine[int(np.argmax([_concentration(td, tr, s) for s in fine]))]
    _log(progress, f"chosen ratio {ratio:.5f} ({mode}), residual slope {a:.6f}")
    frac(0.85)

    # 3. candidate offsets and segmentation
    cand = _candidate_offsets(td, tr, a)
    if len(cand) == 0:
        raise RuntimeError("no consistent offset found")
    frac(0.87)
    path, win = _viterbi(td, tr, a, cand, fd.n_frames)
    frac(0.9)
    K = len(cand)
    segs = []  # (w0, w1, k)
    i = 0
    while i < len(path):
        j = i
        while j + 1 < len(path) and path[j + 1] == path[i]:
            j += 1
        if path[i] != K:
            segs.append([i, j + 1, int(path[i])])
        i = j + 1

    # 4. per-segment inliers, joint fit (shared slope, own intercept)
    o = tr - a * td
    seg_inl = []
    for (w0, w1, k) in segs:
        m = (td >= w0 * win - win) & (td < w1 * win + win) & (np.abs(o - cand[k]) <= 2.5)
        seg_inl.append(m)
    keep = [i for i, m in enumerate(seg_inl) if m.sum() >= 8]
    segs = [segs[i] for i in keep]
    seg_inl = [seg_inl[i] for i in keep]
    for _ in range(3):
        rows_td, rows_tr, rows_k = [], [], []
        for k, m in enumerate(seg_inl):
            rows_td.append(td[m]); rows_tr.append(tr[m]); rows_k.append(np.full(m.sum(), k))
        X_td = np.concatenate(rows_td); Y = np.concatenate(rows_tr); Kk = np.concatenate(rows_k)
        nK = len(seg_inl)
        X = np.zeros((len(Y), nK + 1))
        X[:, 0] = X_td
        X[np.arange(len(Y)), Kk + 1] = 1
        coef, *_ = np.linalg.lstsq(X, Y, rcond=None)
        a = coef[0]
        bs = coef[1:]
        o = tr - a * td
        for k, (w0, w1, _) in enumerate(segs):
            seg_inl[k] = (td >= w0 * win - win) & (td < w1 * win + win) & (np.abs(o - bs[k]) <= 1.5)

    # merge consecutive segments whose offsets agree (dialogue-only stretches between
    # them have too little music to vote, but are almost always continuous)
    order = np.argsort([s[0] for s in segs])
    merged = []
    for k in order:
        w0, w1, _ = segs[k]
        v = int(seg_inl[k].sum())
        if merged and abs(merged[-1][2] - bs[k]) < 3.5:
            pw0, pw1, pb, pv = merged[-1]
            merged[-1] = [pw0, max(pw1, w1), (pb * pv + bs[k] * v) / (pv + v), pv + v]
        else:
            merged.append([w0, w1, bs[k], v])

    frac(0.92)
    # 5. boundaries
    Sd, Sr = fd.S, fr.S
    nd = fd.n_frames
    t_all = np.arange(nd)
    o = tr - a * td
    one_s = int(round(1 / FRAME_S))
    ext = []  # dense-inlier extent per segment
    for (w0, w1, b, v) in merged:
        m = (td >= w0 * win - 2 * win) & (td < w1 * win + 2 * win) & (np.abs(o - b) <= 1.5)
        x = np.sort(td[m])
        if len(x) < 8:
            continue
        dens = np.searchsorted(x, x + one_s) - np.searchsorted(x, x - one_s) - 1
        x = x[dens >= 3]
        if len(x) < 8:
            continue
        ext.append([int(x[0]), int(x[-1]) + 1, b, int(len(x))])
    if not ext:
        raise RuntimeError("no dense matching region found")
    ext.sort(key=lambda e: e[0])
    base = np.nanmedian(_frame_similarity(Sd, Sr, t_all, np.round(a * t_all + ext[0][2] + 777).astype(np.int64)))

    def sim_of(b):
        s = _frame_similarity(Sd, Sr, t_all, np.round(a * t_all + b).astype(np.int64))
        s = np.nan_to_num(s, nan=base)
        return np.convolve(s, np.ones(5) / 5, "same")

    sims = [sim_of(e[2]) for e in ext]
    cums = [np.r_[0, np.cumsum(s)] for s in sims]
    max_ext = int(3 / FRAME_S)
    bounds = [[e[0], e[1], e[2], e[3]] for e in ext]
    # head / tail: continue to the file edges (clipped to the ref range later)
    bounds[0][0] = 0
    bounds[-1][1] = nd
    # between neighbours: one cut c1, then a dub-only gap of exactly the length the
    # offset jump implies (0 if the reference has extra material instead)
    for k in range(1, len(bounds)):
        A, B = bounds[k - 1], bounds[k]
        L = max(0, int(round((A[2] - B[2]) / a)))
        e0, e1 = ext[k - 1][1], ext[k][0]
        lo = max(ext[k - 1][0] + 1, min(e0, e1 - L) - max_ext)
        hi = min(ext[k][1] - 1 - L, max(e0, e1 - L) + max_ext)
        if hi <= lo:  # overlapping evidence: plain cut at the midpoint
            c = (e0 + e1) // 2
            A[1], B[0] = c, c
            continue
        c1 = np.arange(lo, hi + 1)
        Ck, Cn = cums[k - 1], cums[k]
        end = min(nd, hi + L + max_ext)
        F = (Ck[c1] - Ck[lo]) + (Cn[end] - Cn[np.minimum(c1 + L, end)])
        c = int(c1[np.argmax(F)])
        A[1], B[0] = c, c + L
    if _DEBUG:
        print("ext", [(e[0] * FRAME_S, e[1] * FRAME_S, e[2]) for e in ext])
        print("bounds", [(e[0] * FRAME_S, e[1] * FRAME_S) for e in bounds])

    frac(0.94)
    # 6. sample-accurate offsets per segment via GCC-PHAT on the resampled grid
    if mode == "resample":
        dub_grid = _resample(dub_audio, ratio)
    else:
        dub_grid = None
    hop = FRAME_S * sr
    final = []
    gcc_info = []
    for k_b, (f0, f1, b, v) in enumerate(bounds):
        frac(0.94 + 0.06 * k_b / max(1, len(bounds)))
        if f1 - f0 < 10:
            continue
        b_samples = b * hop
        if dub_grid is not None:
            lags = []
            # several windows across the segment, robust median
            n0, n1 = int(f0 * hop), int(f1 * hop)
            L = 8 * sr
            for st in range(n0, max(n0 + 1, n1 - L), L // 2):
                seg_d = dub_grid[st:st + L]
                r0 = int(round(a * st + b_samples))
                if r0 < 0 or r0 + L > len(ref_audio) or len(seg_d) < L:
                    continue
                lag, sharp = _gcc_offset(ref_audio[r0:r0 + L], seg_d, int(0.06 * sr))
                if sharp > 2.0:
                    lags.append(lag)
            spread = float('nan')
            if len(lags) >= 2:
                med = float(np.median(lags))
                b_samples += med
                spread = float(np.median(np.abs(np.array(lags) - med))) / sr * 1000
            gcc_info.append((len(lags), spread))
        else:
            gcc_info.append((0, float('nan')))
        final.append((f0, f1, b_samples / sr, v))

    # convert from analysis grid (ref timescale) to original dub seconds
    # grid time g (s) = dub_time / ratio  ->  ref = a*g + b = (a/ratio)*dub + b
    speed = a / ratio
    segments = []
    for (f0, f1, b_sec, v), (nwin, spread) in zip(final, gcc_info):
        ds = f0 * FRAME_S * ratio
        de = f1 * FRAME_S * ratio
        seg = Segment(ds, de, b_sec, int(v), gcc_windows=nwin, gcc_spread_ms=spread)
        seg.ref_start = speed * ds + b_sec
        seg.ref_end = speed * de + b_sec
        segments.append(seg)
    ref_dur = len(ref_audio) / sr
    for seg in segments:
        if seg.ref_start < 0:
            seg.ref_start = 0.0
            seg.dub_start = (0 - seg.offset) / speed
        if seg.ref_end > ref_dur:
            seg.ref_end = ref_dur
            seg.dub_end = (ref_dur - seg.offset) / speed
    segments = [s_ for s_ in segments if s_.ref_end - s_.ref_start > 0.2]
    segments = _resolve_overlaps(segments, speed)
    total_votes = sum(s.votes for s in segments)
    return Mapping(speed=speed, pitch_mode=mode, segments=segments,
                   ref_duration=len(ref_audio) / sr, dub_duration=len(dub_audio) / sr,
                   confidence=float(total_votes / max(1, len(td))))


def _resolve_overlaps(segments, speed):
    """Trim segments so their ref ranges never overlap (stronger segment wins)."""
    segs = sorted(segments, key=lambda s: s.ref_start)
    changed = True
    while changed:
        changed = False
        for i in range(len(segs) - 1):
            A, B = segs[i], segs[i + 1]
            if B.ref_start < A.ref_end - 1e-6:
                if A.votes >= B.votes:
                    B.ref_start = A.ref_end
                    B.dub_start = (B.ref_start - B.offset) / speed
                else:
                    A.ref_end = B.ref_start
                    A.dub_end = (A.ref_end - A.offset) / speed
                changed = True
        segs = [s for s in segs if s.ref_end - s.ref_start > 0.2]
    return segs
