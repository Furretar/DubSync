"""Independent accuracy check: windowed GCC-PHAT between the reference audio and
the dub as placed by a Mapping. Fingerprints are not used here."""
import numpy as np

from .align import _gcc_offset
from .audio import ANALYSIS_SR


def lin(x, idx):
    """x sampled at fractional indices idx (linear, zero outside). np.interp with
    xp=arange(len(x)) would allocate a full-length index array per call."""
    idx = np.asarray(idx, np.float64)
    i0 = np.floor(idx).astype(np.int64)
    f = (idx - i0).astype(np.float32)
    ok = (i0 >= 0) & (i0 < len(x) - 1)
    out = np.zeros(len(idx), np.float32)
    j = i0[ok]
    out[ok] = x[j] * (1 - f[ok]) + x[j + 1] * f[ok]
    return out


def place(dub, mapping, ref_len, sr=ANALYSIS_SR, t0=None, t1=None):
    """Render the dub on the reference timeline at analysis rate (linear interp).
    t0/t1: only fill that window (the quality checks look at a few seconds at a time)."""
    out = np.zeros(ref_len, np.float32)
    covered = np.zeros(ref_len, bool)
    t_ref = np.arange(ref_len) / sr
    w0 = 0 if t0 is None else max(0, int(t0 * sr))
    w1 = ref_len if t1 is None else min(ref_len, int(np.ceil(t1 * sr)))
    for s in mapping.segments:
        i0 = max(w0, int(np.ceil(s.ref_start * sr)))
        i1 = min(w1, int(np.floor(s.ref_end * sr)))
        if i1 <= i0:
            continue
        td = (t_ref[i0:i1] - s.offset) / mapping.speed * sr
        out[i0:i1] = lin(dub, td)
        covered[i0:i1] = True
    return out, covered


def local_offsets(ref, placed, covered, win=6.0, hop=3.0, search=0.5, sr=ANALYSIS_SR,
                  min_sharp=3.0, boundaries=()):
    """Residual lag (s) of placed vs ref per window. Positive = dub is late.
    A window that crosses a segment boundary would measure a mix of two offsets, so it is
    trimmed to its longer side (dropped if that side is under half a window).
    Returns arrays (centre_s, lag_s, sharpness, reliable)."""
    L = int(win * sr)
    H = int(hop * sr)
    S = int(search * sr)
    bnd = np.array(sorted(int(b * sr) for b in boundaries))
    cs, lags, sh = [], [], []
    for st in range(0, len(ref) - L, H):
        a0, a1 = st, st + L
        if len(bnd):
            inside = bnd[(bnd > a0 + sr // 4) & (bnd < a1 - sr // 4)]
            for b in inside:
                if b - a0 >= a1 - b:
                    a1 = b
                else:
                    a0 = b
            if a1 - a0 < L // 2:
                continue
        if covered[a0:a1].mean() < 0.95:
            continue
        a = ref[a0:a1]
        b = placed[a0:a1]
        if np.std(a) < 1e-4 or np.std(b) < 1e-4:
            continue
        lag, sharp = _gcc_offset(a, b, S)
        cs.append((a0 + a1) / 2 / sr)
        lags.append(-lag / sr)  # b[n] ~ a[n+lag]  ->  dub content early if lag>0
        sh.append(sharp)
    cs, lags, sh = map(np.array, (cs, lags, sh))
    return cs, lags, sh, sh >= min_sharp


def boundaries_of(mapping):
    return [t for s in mapping.segments for t in (s.ref_start, s.ref_end)]


def consistent(lag, tol=0.012, gap=2, radius=5, min_support=3):
    """A window is trusted when at least min_support other windows that do not overlap it
    (index distance gap..radius) measured the same lag. Real offsets hold for many
    windows in a row; chance lags agree in pairs at most."""
    lag = np.asarray(lag)
    n = len(lag)
    sup = np.zeros(n, int)
    for d in range(gap, radius + 1):
        if n > d:
            agree = np.abs(lag[d:] - lag[:-d]) <= tol
            sup[:-d] += agree
            sup[d:] += agree
    return sup >= min_support


def report(ref, dub, mapping, sr=ANALYSIS_SR):
    placed, covered = place(dub, mapping, len(ref), sr)
    c, lag, sh, sharp_ok = local_offsets(ref, placed, covered, sr=sr, boundaries=boundaries_of(mapping))
    # agreement counts only for windows with some peak of their own (repetitive
    # sound can make pure noise agree with itself)
    ok = sharp_ok | (consistent(lag) & (sh >= 1.5))
    # two-scale: a coarse window over 50 ms counts as a failure only if sharp fine
    # windows inside it confirm the same lag; otherwise it is kept as unconfirmed
    unconfirmed = []
    bnd = boundaries_of(mapping)
    for i in np.flatnonzero(ok & (np.abs(lag) > 0.05)):
        t0 = max(0.0, c[i] - 4.0)
        i0, i1 = int(t0 * sr), int(min(len(ref) / sr, c[i] + 4.0) * sr)
        fc, fl, fs, _ = local_offsets(ref[i0:i1], placed[i0:i1], covered[i0:i1], win=2.0, hop=0.5,
                                      search=0.6, sr=sr, boundaries=[b - t0 for b in bnd if t0 < b < c[i] + 4])
        agree = int(((np.abs(fl - lag[i]) < 0.015) & (fs >= 2.0)).sum())
        if agree < 3:
            ok[i] = False
            unconfirmed.append((float(c[i]), float(lag[i])))
    r = {"windows": int(len(c)), "reliable": int(ok.sum()),
         "coverage": float(covered.mean()), "unconfirmed_flags": unconfirmed}
    if ok.sum():
        e = np.abs(lag[ok])
        r.update(median_ms=float(np.median(e) * 1000), p95_ms=float(np.percentile(e, 95) * 1000),
                 max_ms=float(e.max() * 1000), over_50ms=int((e > 0.05).sum()),
                 over_50ms_pct=float((e > 0.05).mean() * 100))
    r["curve"] = [(float(a), float(b), float(s_), bool(o)) for a, b, s_, o in zip(c, lag, sh, ok)]
    return r
