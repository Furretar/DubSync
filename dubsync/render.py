"""Build the synced dub track at full quality and mux the final MKV."""
import json
import os
import re
import subprocess
import tempfile

import numpy as np
import soxr

from .audio import decode

OUT_SR = 48000
FADE_S = 0.010


def _speed_correct(x, speed, pitch_mode, sr=OUT_SR):
    """Return the dub on a clock where 1 s of output = 1 s of reference."""
    if abs(speed - 1) < 1e-7:
        return x
    if pitch_mode == "resample":
        return soxr.resample(x, sr, sr * speed, quality="VHQ").astype(np.float32)
    # pitch preserved: time-stretch only
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "in.f32")
        x.astype(np.float32).tofile(src)
        tempo = 1 / speed
        filt = f"atempo={tempo:.9f}"
        raw = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-f", "f32le", "-ar", str(sr), "-ac", str(x.shape[1]),
             "-i", src, "-af", filt, "-f", "f32le", "-"], check=True, capture_output=True).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, x.shape[1]).copy()


def _fade(n, rising):
    r = np.linspace(0, 1, n, dtype=np.float32)
    return (r if rising else r[::-1])[:, None]


def build_track(dub_path, mapping, ref_path=None, ref_stream=0, gap_fill="ref",
                dub_stream=0, sr=OUT_SR, progress=None, loudness_ref=None, fraction=None):
    """Synced dub audio (n, 2) float32 on the reference timeline, and an info dict.
    gap_fill: 'ref' fills uncovered stretches with the reference audio, 'silence' leaves them empty.
    loudness_ref: (path, audio_stream) whose integrated loudness the dub is normalised to
    (measured over the stretches both tracks share); None keeps the dub's own level."""
    info = {}
    if progress:
        progress("decoding dub at 48 kHz")
    # several files (a reference that merges two episodes) play back to back
    paths = dub_path if isinstance(dub_path, (list, tuple)) else [dub_path]
    frac = fraction or (lambda f: None)
    n_p = len(paths)
    parts = [decode(p, sr=sr, channels=2, stream=dub_stream,
                    progress=(lambda f, k=k: frac(0.5 * (k + f) / n_p)) if fraction else None)
             for k, p in enumerate(paths)]
    dub = parts[0] if n_p == 1 else np.concatenate(parts)
    del parts
    y = _speed_correct(dub, mapping.speed, mapping.pitch_mode, sr)
    del dub                          # y is a new array unless the speed is exactly 1
    n_out = int(round(mapping.ref_duration * sr))
    out = np.zeros((n_out, 2), np.float32)
    cov = np.zeros(n_out, bool)
    nf = int(FADE_S * sr)
    n_seg = max(1, len(mapping.segments))
    for k_seg, s in enumerate(mapping.segments):
        frac(0.55 + 0.35 * k_seg / n_seg)
        i0 = max(0, int(round(s.ref_start * sr)))
        i1 = min(n_out, int(round(s.ref_end * sr)))
        shift = int(round(s.offset * sr))  # y[j] belongs at out[j + shift]
        j0, j1 = i0 - shift, i1 - shift
        if j0 < 0:
            i0 -= j0; j0 = 0
        if j1 > len(y):
            i1 -= j1 - len(y); j1 = len(y)
        if i1 <= i0:
            continue
        piece = y[j0:j1].copy()
        k = min(nf, len(piece) // 2)
        if k:
            if i0 > 0:
                piece[:k] *= _fade(k, True)
            if i1 < n_out:
                piece[-k:] *= _fade(k, False)
        out[i0:i1] += piece
        cov[i0:i1] = True
    del y
    frac(0.9)
    if loudness_ref:
        lp, ls = loudness_ref
        lref = decode(lp, sr=sr, channels=2, stream=ls,
                      progress=(lambda f: frac(0.9 + 0.03 * f)) if fraction else None)
        n = min(len(lref), n_out)
        l_ref = integrated_loudness(lref[:n], sr, cov[:n])
        frac(0.94)
        l_dub = integrated_loudness(out[:n], sr, cov[:n])
        frac(0.95)
        del lref
        if np.isfinite(l_ref) and np.isfinite(l_dub):
            gain_db = float(np.clip(l_ref - l_dub, -20, 20))
            out *= np.float32(10 ** (gain_db / 20))
            limited = _soft_limit(out)
            info.update(loudness_ref_lufs=l_ref, loudness_dub_lufs=l_dub, loudness_gain_db=gain_db,
                        limited_samples=limited)
            if progress:
                progress(f"loudness: dub {l_dub:.1f} LUFS -> {l_ref:.1f} LUFS ({gain_db:+.1f} dB)")
    if gap_fill == "ref" and ref_path and not cov.all():
        if progress:
            progress("filling gaps with level/EQ-matched reference audio")
        ref = decode(ref_path, sr=sr, channels=2, stream=ref_stream,
                     progress=(lambda f: frac(0.95 + 0.03 * f)) if fraction else None)
        if len(ref) < n_out:
            ref = np.concatenate([ref, np.zeros((n_out - len(ref), 2), np.float32)])
        fill_stats = fill_gaps(out, cov, ref, sr, nf)
        if progress and fill_stats:
            progress("gap fill: " + ", ".join(f"{a:.1f}-{b:.1f}s {g:+.1f} dB" for a, b, g in fill_stats))
        info["gap_fill"] = fill_stats
    return out, info


def integrated_loudness(x, sr, mask=None):
    """ITU-R BS.1770-4 integrated loudness (LUFS) of stereo x, optionally only where mask."""
    from scipy.signal import lfilter, bilinear
    # K-weighting: high shelf (+4 dB above ~1.5 kHz) then RLB high-pass (~38 Hz)
    f0, G, Q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    K = np.tan(np.pi * f0 / sr); Vh = 10 ** (G / 20); Vb = Vh ** 0.4996667741545416
    a0 = 1 + K / Q + K * K
    b1 = [(Vh + Vb * K / Q + K * K) / a0, 2 * (K * K - Vh) / a0, (Vh - Vb * K / Q + K * K) / a0]
    a1 = [1, 2 * (K * K - 1) / a0, (1 - K / Q + K * K) / a0]
    f0, Q = 38.13547087602444, 0.5003270373238773
    K = np.tan(np.pi * f0 / sr)
    a2 = [1, 2 * (K * K - 1) / (1 + K / Q + K * K), (1 - K / Q + K * K) / (1 + K / Q + K * K)]
    b2 = [1, -2, 1]
    # filtered a minute at a time, carrying the filter state: the same numbers as one call,
    # without two float64 copies of the whole episode (~1.1 GB each)
    z1 = np.zeros((len(a1) - 1, x.shape[1]))
    z2 = np.zeros((len(a2) - 1, x.shape[1]))
    step = 60 * sr
    # running sum of per-sample power, written in place (no concatenated copies)
    c = np.empty(len(x) + 1)
    c[0] = 0.0
    for i in range(0, len(x), step):
        y1, z1 = lfilter(b1, a1, x[i:i + step], axis=0, zi=z1)
        y2, z2 = lfilter(b2, a2, y1, axis=0, zi=z2)
        c[i + 1:i + 1 + len(y2)] = (y2.astype(np.float64) ** 2).sum(1)
    del y1, y2
    p_len = len(x)
    np.cumsum(c[1:], out=c[1:])
    blk, hop = int(0.4 * sr), int(0.1 * sr)
    st = np.arange(0, p_len - blk, hop)
    z = (c[st + blk] - c[st]) / blk
    del c
    if mask is not None:
        cm = np.empty(len(mask) + 1, np.int64)
        cm[0] = 0
        np.cumsum(mask, dtype=np.int64, out=cm[1:])
        z = z[(cm[st + blk] - cm[st]) == blk]
    if len(z) == 0:
        return float("-inf")
    l = -0.691 + 10 * np.log10(z + 1e-20)
    z = z[l > -70]
    if len(z) == 0:
        return float("-inf")
    rel = -0.691 + 10 * np.log10(z.mean()) - 10
    z = z[-0.691 + 10 * np.log10(z) > rel]
    return float(-0.691 + 10 * np.log10(z.mean()))


def _soft_limit(x, thr=0.89):
    """Soft-knee limiter in place (only acts above thr); returns samples touched."""
    a = np.abs(x)
    m = a > thr
    n = int(m.sum())
    if n:
        over = a[m] - thr
        x[m] = np.sign(x[m]) * (thr + (1 - thr) * np.tanh(over / (1 - thr)))
    return n


def _eq_filter(out, ref, cov, sr, n_fft=4096, taps=2049, max_db=6.0):
    """FIR that makes the reference sound like the dub mix (long-term spectrum match)."""
    from scipy.signal import firwin2
    idx = np.flatnonzero(cov[: len(out) - n_fft : n_fft // 2])
    if len(idx) < 50:
        return None
    rng = np.random.default_rng(0)
    starts = rng.choice(idx, size=min(400, len(idx)), replace=False) * (n_fft // 2)
    win = np.hanning(n_fft)[:, None]
    P_out = np.zeros(n_fft // 2 + 1)
    P_ref = np.zeros(n_fft // 2 + 1)
    for st in starts:
        a = out[st:st + n_fft] * win
        b = ref[st:st + n_fft] * win
        P_out += (np.abs(np.fft.rfft(a, axis=0)) ** 2).sum(1)
        P_ref += (np.abs(np.fft.rfft(b, axis=0)) ** 2).sum(1)
    f = np.fft.rfftfreq(n_fft, 1 / sr)
    # third-octave bands from 40 Hz
    centres = 40 * 2 ** (np.arange(0, 30) / 3)
    centres = centres[centres < sr / 2 * 0.9]
    gains_db = []
    for fc in centres:
        m = (f >= fc / 2 ** (1 / 6)) & (f < fc * 2 ** (1 / 6))
        if P_ref[m].sum() <= 0 or P_out[m].sum() <= 0:
            gains_db.append(0.0)
            continue
        gains_db.append(10 * np.log10(P_out[m].sum() / P_ref[m].sum()))
    g = np.array(gains_db)
    g -= np.median(g)            # shape only; overall level is matched per gap
    g = np.clip(g, -max_db, max_db)
    g = np.convolve(np.pad(g, 1, mode="edge"), [0.25, 0.5, 0.25], "valid")
    freqs = np.r_[0, centres, sr / 2] / (sr / 2)
    amps = 10 ** (np.r_[g[0], g, g[-1]] / 20)
    return firwin2(taps, freqs, amps)


def fill_gaps(out, cov, ref, sr, nf, ctx_s=30.0, max_db=15.0):
    """Fill uncovered stretches of out with the reference audio, EQ'd to the dub's
    tonal balance and gain-matched to the dub around each gap. Returns [(t0, t1, dB)]."""
    from scipy.signal import fftconvolve
    gaps = [(g0, g1) for g0, g1 in _runs(~cov) if g1 - g0 >= 2]
    if not gaps:
        return []
    h = _eq_filter(out, ref, cov, sr)
    # EQ only the stretches that are used (gaps, their context, the gain samples), each
    # with a filter-length margin: the same values as EQ-ing the whole reference, which
    # took ~2 GB for a 24-minute episode
    from scipy.signal import oaconvolve
    M = len(h) if h is not None else 0
    half = (M - 1) // 2

    def eq(seg_start, seg_end):
        if h is None:
            return ref[seg_start:seg_end]
        a0, a1 = max(0, seg_start - M), min(len(ref), seg_end + M)
        res = np.empty((seg_end - seg_start, ref.shape[1]), np.float32)
        j = seg_start + half - a0
        for c in range(ref.shape[1]):
            full = oaconvolve(ref[a0:a1, c], h, mode="full")
            res[:, c] = full[j:j + (seg_end - seg_start)]
        return res

    def rms(x):
        return float(np.sqrt(np.mean(x.astype(np.float64) ** 2) + 1e-12))

    # episode-wide fallback gain over covered audio
    sel = np.flatnonzero(cov[::sr])[:: max(1, int(cov.sum() / sr / 300))] * sr
    g_all = None
    if len(sel) > 10:
        a = np.concatenate([out[i:i + sr // 2] for i in sel])
        b = np.concatenate([eq(i, min(len(ref), i + sr // 2)) for i in sel])
        g_all = rms(a) / rms(b)
    stats = []
    ctx = int(ctx_s * sr)
    for g0, g1 in gaps:
        # context: covered samples within ctx before and after the gap
        lo, hi = max(0, g0 - ctx), min(len(out), g1 + ctx)
        mask = cov[lo:hi].copy()
        mask[g0 - lo:g1 - lo] = False
        gain = g_all
        if mask.sum() > sr * 3:
            ix = np.flatnonzero(mask) + lo
            a = out[ix]
            ref_ctx = eq(lo, hi)
            b = ref_ctx[ix - lo]
            # ignore near-silence where the ratio is meaningless
            loud = (np.abs(a).max(1) > 1e-3) & (np.abs(b).max(1) > 1e-3)
            if loud.sum() > sr:
                gain = rms(a[loud]) / rms(b[loud])
        if gain is None:
            gain = 1.0
        gain = float(np.clip(gain, 10 ** (-max_db / 20), 10 ** (max_db / 20)))
        piece = eq(g0, g1) * gain
        k = min(nf, len(piece) // 2)
        if k:
            piece[:k] *= _fade(k, True)
            piece[-k:] *= _fade(k, False)
        out[g0:g1] += piece
        stats.append((g0 / sr, g1 / sr, 20 * np.log10(gain)))
    return stats


def _runs(mask):
    d = np.diff(np.r_[0, mask.astype(np.int8), 0])
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)))


def encode(track, out_path, sr=OUT_SR, bitrate="160k", fraction=None):
    codec = ["-c:a", "libopus", "-b:a", bitrate] if out_path.endswith((".opus", ".mka")) else \
        ["-c:a", "flac"]
    tmp = out_path + ".part" + os.path.splitext(out_path)[1]
    p = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "f32le", "-ar", str(sr),
                          "-ac", str(track.shape[1]), "-i", "-", *codec, tmp], stdin=subprocess.PIPE)
    step = sr * 30
    for i in range(0, len(track), step):
        p.stdin.write(np.ascontiguousarray(track[i:i + step]).tobytes())
        if fraction:
            fraction(min(1.0, (i + step) / max(1, len(track))))
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError("ffmpeg encode failed")
    os.replace(tmp, out_path)


FURRETAR_STYLE = {
    # matches the user's releases (e.g. One Piece 1089): dub first but not default,
    # Japanese default, CC subs before the release's own subs, nothing else default
    "dub_lang": "cmn", "dub_name": "Mandarin (Taiwan)", "dub_default": False,
    "sub_lang": "cmn", "sub_name": "Taiwan CHT (CC)", "sub_default": False,
    "default_audio_lang": "jpn",
}


def mux(video_path, dub_audio_path, sub_path, out_path, style=None, **legacy):
    """Video file (all its tracks) + synced dub audio + synced subs -> MKV.
    Track order: video, dub audio, the video's audio, dub subs, the video's subs."""
    st = dict(FURRETAR_STYLE)
    st.update(style or {})
    info = json.loads(subprocess.run(["mkvmerge", "-J", video_path], check=True, capture_output=True,
                                     text=True, encoding="utf-8").stdout)
    yn = lambda b: "yes" if b else "no"
    cmd = ["mkvmerge", "-q", "-o", out_path + ".part"]
    cmd += ["--language", f"0:{st['dub_lang']}", "--track-name", f"0:{st['dub_name']}",
            "--default-track-flag", f"0:{yn(st['dub_default'])}", dub_audio_path]
    order = ["0:0"]
    fid = 1
    if sub_path:
        cmd += ["--language", f"0:{st['sub_lang']}", "--track-name", f"0:{st['sub_name']}",
                "--default-track-flag", f"0:{yn(st['sub_default'])}", "--sub-charset", "0:UTF-8", sub_path]
        order.append(f"{fid}:0")
        fid += 1
    vids, auds, subs_ = [], [], []
    flags = []
    want = st.get("default_audio_lang")
    chosen = None
    for t in info["tracks"]:
        if t["type"] == "video":
            vids.append(t["id"])
        elif t["type"] == "audio":
            auds.append(t["id"])
            lang = (t["properties"].get("language") or "")
            if want and chosen is None and lang.startswith(want[:2]):
                chosen = t["id"]
        elif t["type"] == "subtitles":
            subs_.append(t["id"])
            flags += ["--default-track-flag", f"{t['id']}:no"]
    for a in auds:
        if want:
            flags += ["--default-track-flag", f"{a}:{yn(a == chosen)}"]
        elif st["dub_default"]:
            flags += ["--default-track-flag", f"{a}:no"]
    cmd += flags + [video_path]
    dub_audio, dub_sub = order[0], order[1:]
    order = ([f"{fid}:{v}" for v in vids] + [dub_audio] + [f"{fid}:{a}" for a in auds]
             + dub_sub + [f"{fid}:{s_}" for s_ in subs_])
    cmd += ["--track-order", ",".join(order)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if r.returncode not in (0, 1):  # 1 = warnings
        raise RuntimeError("mkvmerge failed: " + r.stdout + r.stderr)
    os.replace(out_path + ".part", out_path)


def mux_multi(video_path, audios, subs_, out_path, default_audio_lang="jpn", fraction=None,
              track_edits=None, to_srt=False, work_dir=None, layout=None, audio_keys=None, sub_keys=None,
              _fixed=False):
    """Video file (its tracks) + several dub audios + their subs -> MKV.
    audios/subs_: [(path, lang, name, default)]. Order: video, dub audios, the video's audio,
    dub subs, the video's subs. The video's audio in default_audio_lang becomes default.
    track_edits: {track id: {"type", "keep", "lang", "name", "default", "forced"}} for the video
    file's own tracks ("Modify Old Tracks"). to_srt: the video's text subtitles become SRT.
    layout: {"audio": [key], "subtitles": [key]} = the enabled tracks in output order ("Manage
    Tracks"); keys "dub:<label>" (audio_keys / sub_keys name the dub entries) or "ref:<track id>"
    of the video file; anything not listed is left out."""
    info = json.loads(subprocess.run(["mkvmerge", "-J", video_path], check=True, capture_output=True,
                                     text=True, encoding="utf-8").stdout)
    edits = {int(k): v for k, v in (track_edits or {}).items()}
    yn = lambda b: "yes" if b else "no"
    audio_keys = audio_keys or [None] * len(audios)
    sub_keys = sub_keys or [None] * len(subs_)
    if layout is not None:
        on_a, on_s = set(layout.get("audio", [])), set(layout.get("subtitles", []))
        keep_a = [k in on_a for k in audio_keys]
        keep_s = [k in on_s for k in sub_keys]
        audios = [x for x, k in zip(audios, keep_a) if k]; audio_keys = [x for x, k in zip(audio_keys, keep_a) if k]
        subs_ = [x for x, k in zip(subs_, keep_s) if k]; sub_keys = [x for x, k in zip(sub_keys, keep_s) if k]
    cmd = ["mkvmerge", "-q", "-o", out_path + ".part"]
    fid = 0
    a_ids, s_ids, key_ids = [], [], {}
    for (path, lang, name, default), key in zip(audios, audio_keys):
        cmd += ["--language", f"0:{lang}", "--track-name", f"0:{name}", "--default-track-flag", f"0:{yn(default)}", path]
        a_ids.append(f"{fid}:0"); key_ids[("a", key)] = f"{fid}:0"; fid += 1
    for (path, lang, name, default), key in zip(subs_, sub_keys):
        cmd += ["--language", f"0:{lang}", "--track-name", f"0:{name}", "--default-track-flag", f"0:{yn(default)}",
                "--sub-charset", "0:UTF-8", path]
        s_ids.append(f"{fid}:0"); key_ids[("s", key)] = f"{fid}:0"; fid += 1
    vids, auds, vsubs, flags, chosen, drop = [], [], [], [], None, {"video": [], "audio": [], "subtitles": []}
    converted = {}                   # video sub id -> "fid:0" of its SRT copy
    for t in info["tracks"]:
        e = edits.get(t["id"]) or {}
        if e and e.get("type") not in (None, t["type"]):
            e = {}                   # another file whose track numbers differ
        listed = layout is None or t["type"] == "video" or \
            f"ref:{t['id']}" in layout.get("audio" if t["type"] == "audio" else "subtitles", [])
        if e.get("keep") is False or not listed:
            drop[t["type"]].append(t["id"]); continue
        props = t["properties"]
        lang = e.get("lang") or props.get("language") or "und"
        name = e["name"] if e.get("name") is not None else props.get("track_name") or ""
        if t["type"] == "video":
            vids.append(t["id"])
        elif t["type"] == "audio":
            auds.append(t["id"])
            if chosen is None and lang.startswith(default_audio_lang[:2]):
                chosen = t["id"]
        elif t["type"] == "subtitles":
            if to_srt and work_dir and ("SubStation" in t["codec"] or "WebVTT" in t["codec"] or "Timed Text" in t["codec"]):
                srt = os.path.join(work_dir, f"ref_sub_{t['id']}.srt")
                r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", video_path, "-map", f"0:{t['id']}", srt],
                                   capture_output=True)
                if r.returncode == 0:
                    default = e["default"] if e.get("default") is not None else False
                    cmd += ["--language", f"0:{lang}", "--track-name", f"0:{name}",
                            "--default-track-flag", f"0:{yn(default)}", "--sub-charset", "0:UTF-8"]
                    if e.get("forced") is not None:
                        cmd += ["--forced-display-flag", f"0:{yn(e['forced'])}"]
                    cmd.append(srt)
                    converted[t["id"]] = f"{fid}:0"; fid += 1
                    drop["subtitles"].append(t["id"])
                    vsubs.append(t["id"])
                    continue
            vsubs.append(t["id"])
            if e.get("default") is None:
                flags += ["--default-track-flag", f"{t['id']}:no"]
        if e.get("lang"):
            flags += ["--language", f"{t['id']}:{e['lang']}"]
        if e.get("name") is not None:
            flags += ["--track-name", f"{t['id']}:{e['name']}"]
        if e.get("default") is not None:
            flags += ["--default-track-flag", f"{t['id']}:{yn(e['default'])}"]
        if e.get("forced") is not None:
            flags += ["--forced-display-flag", f"{t['id']}:{yn(e['forced'])}"]
    for a in auds:
        if (edits.get(a) or {}).get("default") is None:
            flags += ["--default-track-flag", f"{a}:{yn(a == chosen)}"]
    for kind, opt in (("video", "--video-tracks"), ("audio", "--audio-tracks"), ("subtitles", "--subtitle-tracks")):
        if drop[kind]:
            flags += [opt, "!" + ",".join(map(str, drop[kind]))]
    cmd += flags + [video_path]
    if layout is None:
        order = ([f"{fid}:{v}" for v in vids] + a_ids + [f"{fid}:{a}" for a in auds] + s_ids +
                 [converted.get(x, f"{fid}:{x}") for x in vsubs])
    else:                            # the order shown in Manage Tracks
        order = [f"{fid}:{v}" for v in vids]
        for kind, keys, ref_ids in (("a", layout.get("audio", []), auds), ("s", layout.get("subtitles", []), vsubs)):
            for k in keys:
                if k.startswith("ref:"):
                    i = int(k[4:])
                    if i in ref_ids:
                        order.append(converted.get(i, f"{fid}:{i}"))
                elif (kind, k) in key_ids:
                    order.append(key_ids[(kind, k)])
    cmd += ["--track-order", ",".join(order)]
    # --gui-mode prints "#GUI#progress 37%" lines: the bar follows mkvmerge itself
    cmd = [c for c in cmd if c != "-q"]
    cmd.insert(1, "--gui-mode")
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace")
    msgs = []
    for line in p.stdout:
        m = re.match(r"#GUI#progress (\d+)%", line)
        if m:
            if fraction:
                fraction(int(m.group(1)) / 100)
        elif line.strip():
            msgs.append(line.strip())
    if p.wait() not in (0, 1):
        errs = [re.sub(r"^#GUI#(error|warning) ", "", x) for x in msgs if x.startswith(("#GUI#error", "#GUI#warning"))]
        if any("unsupported audio format" in e.lower() for e in errs) and not _fixed and work_dir:
            # e.g. ADPCM audio in an old AVI, which mkvmerge cannot read: the same file with its
            # audio as FLAC (lossless; video and subtitles copied) is muxed instead
            fixed = os.path.join(work_dir, "reference_flac.mkv")
            r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-fflags", "+genpts", "-i", video_path, "-map", "0", "-c", "copy",
                                "-c:a", "flac", fixed], capture_output=True, text=True)
            if r.returncode == 0:
                try:
                    os.remove(out_path + ".part")
                except OSError:
                    pass
                try:
                    return mux_multi(fixed, audios, subs_, out_path, default_audio_lang, fraction, track_edits,
                                     to_srt, work_dir, layout, audio_keys, sub_keys, _fixed=True)
                finally:
                    try:
                        os.remove(fixed)
                    except OSError:
                        pass
        raise RuntimeError("mkvmerge failed: Error: " + "\n".join(errs or msgs[-5:]))
    os.replace(out_path + ".part", out_path)
