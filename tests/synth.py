"""Synthetic episodes with a known ground-truth map, to test the aligner."""
import numpy as np
from scipy.signal import lfilter

SR = 8000


def music(seconds, seed):
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    x = np.zeros(n, np.float32)
    t = 0
    while t < n:
        dur = int(rng.uniform(0.12, 0.6) * SR)
        f0 = 110 * 2 ** (rng.integers(0, 36) / 12)
        tt = np.arange(min(dur, n - t)) / SR
        env = np.exp(-tt * rng.uniform(2, 8))
        note = sum(np.sin(2 * np.pi * f0 * h * tt) / h for h in range(1, 6))
        x[t:t + len(tt)] += (0.3 * env * note).astype(np.float32)
        if rng.random() < 0.3:  # percussion
            k = min(int(0.05 * SR), n - t)
            x[t:t + k] += (rng.standard_normal(k) * np.exp(-np.arange(k) / 80) * 0.4).astype(np.float32)
        t += int(dur * rng.uniform(0.4, 1.0))
    return x


def speech(seconds, seed, level=0.5):
    """Speech-like: formant-filtered noise and pitch pulses, syllable-modulated."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    src = rng.standard_normal(n).astype(np.float32)
    pulses = np.zeros(n, np.float32)
    pos = 0.0
    while pos < n:
        pulses[int(pos)] = 3
        pos += SR / rng.uniform(100, 250)
    s = lfilter([1], [1, -1.3, 0.8], src * 0.3 + pulses)
    syl = np.repeat(rng.random(n // 1600 + 1) > 0.45, 1600)[:n]
    sm = np.convolve(syl.astype(float), np.ones(400) / 400, "same")
    s = s * sm
    return (level * s / (np.abs(s).max() + 1e-9)).astype(np.float32)


def build(ratio=25 / 23.976, seed=0, length=360):
    """Returns ref, dub, truth(dub_times)->ref_times (NaN = not in ref)."""
    M = music(length, seed)
    ref = M + speech(length, seed + 100)
    # dub timeline in ref-seconds: intro(other) 8s, ref[0:120], commercial 15s,
    # ref[120:200], (ref[200:212] cut), ref[212:end]
    other = music(30, seed + 7)
    pieces = [("x", other[:8 * SR]), (0, M[:120 * SR]), ("x", other[8 * SR:23 * SR]),
              (120, M[120 * SR:200 * SR]), (212, M[212 * SR:])]
    segs, cur = [], 0.0
    arr = []
    for start, p in pieces:
        dur = len(p) / SR
        if start != "x":
            segs.append((cur, cur + dur, start))
        cur += dur
        arr.append(p)
    dub_ref_scale = np.concatenate(arr)
    dub_ref_scale = dub_ref_scale + speech(len(dub_ref_scale) / SR, seed + 200)
    # change speed (resample => pitch moves too): dub duration = ratio * ...
    from fractions import Fraction
    from scipy.signal import resample_poly
    fr = Fraction(ratio).limit_denominator(1000)
    dub = resample_poly(dub_ref_scale, fr.numerator, fr.denominator).astype(np.float32)
    real_ratio = fr.numerator / fr.denominator

    def truth(td):
        g = np.asarray(td) / real_ratio
        out = np.full(g.shape, np.nan)
        for a, b, s in segs:
            m = (g >= a) & (g < b)
            out[m] = g[m] - a + s
        return out
    return ref, dub, truth
