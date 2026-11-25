"""Landmark (spectral-peak pair) fingerprints, robust to a different voice track
laid over the same music and effects."""
import numpy as np
from scipy.ndimage import maximum_filter

from .audio import ANALYSIS_SR

N_FFT = 512          # 64 ms at 8 kHz
HOP = 128            # 16 ms frames
FRAME_S = HOP / ANALYSIS_SR
PEAKS_PER_SEC = 40
FAN_LOOKAHEAD = 24
MAX_DT = 63
MAX_DF = 80


def spectrogram(x, hop_scale=1.0):
    """Log-magnitude STFT. hop_scale>1 stretches the frame grid so a slower,
    pitch-preserved recording lands on the reference time grid."""
    hop = HOP * hop_scale
    n_frames = int((len(x) - N_FFT) / hop) + 1
    if n_frames <= 0:
        return np.zeros((0, N_FFT // 2 + 1), np.float32)
    starts = np.round(np.arange(n_frames) * hop).astype(np.int64)
    win = np.hanning(N_FFT).astype(np.float32)
    out = np.empty((n_frames, N_FFT // 2 + 1), np.float32)
    step = 4096
    idx = np.arange(N_FFT)
    for i in range(0, n_frames, step):
        s = starts[i:i + step]
        frames = x[s[:, None] + idx[None, :]] * win
        out[i:i + step] = np.log(np.abs(np.fft.rfft(frames, axis=1)) + 1e-6)
    return out


def peaks(S):
    """(t, f) of prominent local maxima, capped per second."""
    S2 = S[:, 4:]  # drop < 60 Hz
    mx = maximum_filter(S2, size=(11, 15), mode="constant", cval=-np.inf)
    cand = (S2 == mx) & (S2 > np.median(S2) + 1.0)
    t, f = np.nonzero(cand)
    v = S2[t, f]
    # keep the strongest per 1-second block
    block = (t * FRAME_S).astype(np.int64)
    order = np.lexsort((-v, block))
    t, f, block = t[order], f[order], block[order]
    first = np.r_[0, np.flatnonzero(np.diff(block)) + 1]
    rank = np.arange(len(t)) - np.repeat(first, np.diff(np.r_[first, len(t)]))
    keep = rank < PEAKS_PER_SEC
    t, f = t[keep], f[keep] + 4
    o = np.lexsort((f, t))
    return t[o].astype(np.int64), f[o].astype(np.int64)


def hashes(t, f):
    """Pair each anchor with later peaks; hash = (f1, f2, dt)."""
    hs, ts = [], []
    n = len(t)
    for k in range(1, FAN_LOOKAHEAD + 1):
        a = np.arange(n - k)
        b = a + k
        dt = t[b] - t[a]
        df = f[b] - f[a]
        ok = (dt >= 1) & (dt <= MAX_DT) & (np.abs(df) <= MAX_DF)
        a, b = a[ok], b[ok]
        hs.append((f[a] << 15) | (f[b] << 6) | (t[b] - t[a]))
        ts.append(t[a])
    if not hs:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    return np.concatenate(hs), np.concatenate(ts)


class Fingerprint:
    def __init__(self, x, hop_scale=1.0):
        self.S = spectrogram(x, hop_scale)
        self.t, self.f = peaks(self.S)
        self.h, self.ht = hashes(self.t, self.f)
        self.n_frames = len(self.S)


def match(ref, dub, max_per_hash=20):
    """All (dub_frame, ref_frame) pairs sharing a hash."""
    order = np.argsort(ref.h, kind="stable")
    rh, rt = ref.h[order], ref.ht[order]
    lo = np.searchsorted(rh, dub.h, "left")
    hi = np.searchsorted(rh, dub.h, "right")
    cnt = hi - lo
    ok = (cnt > 0) & (cnt <= max_per_hash)
    lo, cnt, dt = lo[ok], cnt[ok], dub.ht[ok]
    if len(lo) == 0:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    rep = np.repeat(np.arange(len(lo)), cnt)
    offs = np.arange(cnt.sum()) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    return dt[rep], rt[lo[rep] + offs]
