"""Subtitle handling: parse/write SRT and ASS (an ASS file stays ASS: only the times
change), map through the audio Mapping, and refine against a Whisper transcript of the
synced dub audio."""
import difflib
import os
import re
from dataclasses import dataclass

import numpy as np

_TS = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")


@dataclass
class Cue:
    start: float
    end: float
    text: str
    raw: object = None       # ASS: the event's fields, written back unchanged except the times


def _t(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")[:3]) / 1000


def read_srt(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-16", "gb18030", "big5"):
        try:
            txt = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    cues = []
    for block in re.split(r"\r?\n\s*\r?\n", txt.strip()):
        lines = block.strip().splitlines()
        for i, l in enumerate(lines):
            m = _TS.search(l)
            if m:
                g = m.groups()
                cues.append(Cue(_t(*g[:4]), _t(*g[4:]), "\n".join(lines[i + 1:]).strip()))
                break
    return cues


def _decode(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-16", "gb18030", "big5"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _ass_t(x):
    h, m, s = x.strip().split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def _ass_fmt(t):
    cs = int(round(max(0.0, t) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def ass_plain(text):
    """The words of an ASS event: no {override tags}, \\N as a line break."""
    t = re.sub(r"\{[^}]*\}", "", text)
    return t.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ").strip()


def read_ass(path):
    """(cues, doc): Dialogue events as cues (text without tags, raw = all fields) and the
    file's header (script info, styles) plus its [Events] Format line, to write it back."""
    lines = _decode(path).splitlines()
    head, fmt, cues, section, seen_events = [], None, [], "", False
    for line in lines:
        s_ = line.strip()
        low = s_.lower()
        if low.startswith("[") and low.endswith("]"):
            if seen_events and low != "[events]":
                section = "ignore"       # a second header pasted after the events: not used
                continue
            section = low
            seen_events = seen_events or low == "[events]"
            if section != "[events]" and line not in head:
                head.append(line)
            continue
        if section == "ignore":
            continue
        if section != "[events]":
            if not (section == "" and not s_) and line not in head[-1:]:
                head.append(line)
            continue
        if low.startswith("format:"):
            fmt = fmt or [f.strip().lower() for f in s_.split(":", 1)[1].split(",")]
        elif low.startswith("dialogue:") and fmt:
            vals = s_.split(":", 1)[1].lstrip().split(",", len(fmt) - 1)
            if len(vals) != len(fmt):
                continue
            f = dict(zip(fmt, vals))
            try:
                cues.append(Cue(_ass_t(f["start"]), _ass_t(f["end"]), ass_plain(f.get("text", "")), raw=vals))
            except (KeyError, ValueError):
                continue
    fmt = fmt or ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
    while head and not head[-1].strip():
        head.pop()
    names = {"layer": "Layer", "start": "Start", "end": "End", "style": "Style", "name": "Name", "marginl": "MarginL",
             "marginr": "MarginR", "marginv": "MarginV", "effect": "Effect", "text": "Text", "actor": "Actor"}
    head += ["", "[Events]", "Format: " + ", ".join(names.get(x, x.capitalize()) for x in fmt)]
    return cues, {"head": head, "format": fmt}


def merge_ass_docs(docs):
    """One header for pieces from several files: the first file's, plus styles it lacks."""
    if not docs:
        return None
    head = list(docs[0]["head"])
    names = {l.split(":", 1)[1].split(",")[0].strip() for l in head if l.strip().lower().startswith("style:")}
    extra = []
    for d in docs[1:]:
        for l in d["head"]:
            if l.strip().lower().startswith("style:"):
                n = l.split(":", 1)[1].split(",")[0].strip()
                if n not in names:
                    names.add(n); extra.append(l)
    if extra:
        last = max(i for i, l in enumerate(head) if l.strip().lower().startswith(("style:", "format:")) and
                   i < next((k for k, x in enumerate(head) if x.strip().lower() == "[events]"), len(head)))
        head[last + 1:last + 1] = extra
    return {"head": head, "format": docs[0]["format"]}


def write_ass(cues, doc, path):
    fmt = doc["format"]
    i_s, i_e = fmt.index("start"), fmt.index("end")
    with open(path, "w", encoding="utf-8-sig") as f:
        f.write("\n".join(doc["head"]).rstrip("\n") + "\n")
        for c in sorted(cues, key=lambda c: c.start):
            if c.raw is None or c.end <= 0 or c.end <= c.start:
                continue
            vals = list(c.raw)
            vals[i_s], vals[i_e] = _ass_fmt(c.start), _ass_fmt(c.end)
            f.write("Dialogue: " + ",".join(vals) + "\n")


def _fmt(t):
    t = max(0.0, t)
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(cues, path):
    with open(path, "w", encoding="utf-8") as f:
        n = 0
        for c in cues:
            if c.end <= 0 or c.end <= c.start:
                continue
            n += 1
            f.write(f"{n}\n{_fmt(c.start)} --> {_fmt(c.end)}\n{c.text}\n\n")


MAX_GAP = 2.0    # s of slack at the edge of an unmapped stretch
LONG_GAP = 30.0  # s: an unmapped stretch this long is not part of the episode


def apply_mapping(cues, mapping, sub_offset=0.0, max_gap=MAX_GAP):
    """Sub times are assumed to be on the dub's timeline (+ sub_offset). Cues in parts of
    the dub that map nowhere (the other episodes of a joined dub file, recaps, previews)
    are dropped: mapped to the nearest stretch they piled up at its edges as hundreds of
    wrong lines (Conan 0333: 2,128 lines for one episode)."""
    t = np.array([c.start + sub_offset for c in cues])
    keep = np.ones(len(cues), bool)
    if mapping.segments and max_gap is not None:
        # unmapped stretches of the dub: before the first segment, between segments,
        # after the last. Short ones are inside the episode (dialogue the aligner skipped)
        # and keep their lines; long ones belong to other content.
        segs = sorted(mapping.segments, key=lambda s: s.dub_start)
        edges = [(-np.inf, segs[0].dub_start)] + [(a.dub_end, b.dub_start) for a, b in zip(segs, segs[1:])] \
            + [(segs[-1].dub_end, np.inf)]
        for lo, hi in edges:
            if hi - lo < LONG_GAP:
                continue
            keep &= ~((t > lo + max_gap) & (t < hi - max_gap))
    cues = [c for c, k in zip(cues, keep) if k]
    st = mapping.dub_to_ref_nearest(np.array([c.start + sub_offset for c in cues]))
    en = mapping.dub_to_ref_nearest(np.array([c.end + sub_offset for c in cues]))
    return [Cue(float(a), float(max(b, a + 0.2)), c.text, c.raw) for a, b, c in zip(st, en, cues)]


# ---------------------------------------------------------------- whisper refinement
_conv = None


def _norm(s):
    global _conv
    if _conv is None:
        import opencc
        try:
            _conv = opencc.OpenCC("t2s")        # opencc-python-reimplemented
        except Exception:
            _conv = opencc.OpenCC("t2s.json")   # official binding (nixpkgs)
    s = _conv.convert(re.sub(r"<[^>]*>|\{[^}]*\}", "", s))    # no markup (<font>, {\pos})
    return "".join(ch for ch in s if ch.isalnum()).lower()     # lower: Latin-script dubs


_MODELS = {}


def transcribe(audio16k, model_size="small", model_dir=None, threads=4, progress=None, device="auto", fraction=None,
               language="zh"):
    """language: Whisper code (e.g. "zh", "en"); None detects it from the audio."""
    """Return list of (char, time_s) from Whisper word timestamps (GPU when available)."""
    from .winenv import setup_cuda_dlls
    setup_cuda_dlls()
    from faster_whisper import WhisperModel
    key = (model_size, device)
    if key not in _MODELS:
        model = None
        if device in ("auto", "cuda"):
            try:
                import ctranslate2
                if ctranslate2.get_cuda_device_count() > 0:
                    model = WhisperModel(model_size, device="cuda", compute_type="int8_float32",
                                         download_root=model_dir)
            except Exception:
                model = None
        if model is None:
            model = WhisperModel(model_size, device="cpu", compute_type="int8", cpu_threads=threads,
                                 download_root=model_dir)
        _MODELS[key] = model
    model = _MODELS[key]
    segs, info = model.transcribe(audio16k, language=language, word_timestamps=True,
                                  vad_filter=True, beam_size=1, condition_on_previous_text=False)
    chars = []
    total = len(audio16k) / 16000
    for seg in segs:
        if progress:
            progress(f"whisper {seg.end / total * 100:.0f}%")
        if fraction:
            fraction(min(1.0, seg.end / total))
        for w in seg.words or []:
            t = _norm(w.word)
            if not t:
                continue
            d = (w.end - w.start) / len(t)
            for i, ch in enumerate(t):
                chars.append((ch, w.start + i * d))
    return chars


def _levels(vals, switch=3.0, cap=1.0):
    """Piecewise-constant fit of per-line offsets (Viterbi over candidate levels)."""
    h, edges = np.histogram(vals, bins=np.arange(vals.min() - 0.1, vals.max() + 0.15, 0.05))
    hs = np.convolve(h, [1, 1, 1], "same")
    cands = []
    for i in np.argsort(-hs):
        if hs[i] < 4:
            break
        c = 0.5 * (edges[i] + edges[i + 1])
        if all(abs(c - x) > 0.15 for x in cands):
            cands.append(c)
    if not cands:
        return np.full(len(vals), np.median(vals))
    C = np.array(cands)
    cost = np.minimum(np.abs(vals[:, None] - C[None, :]), cap)
    n, K = cost.shape
    acc = cost[0].copy()
    back = np.zeros((n, K), int)
    for i in range(1, n):
        b = int(np.argmin(acc))
        stay = acc
        jump = acc[b] + switch
        back[i] = np.where(jump < stay, b, np.arange(K))
        acc = np.minimum(stay, jump) + cost[i]
    path = np.zeros(n, int)
    path[-1] = int(np.argmin(acc))
    for i in range(n - 1, 0, -1):
        path[i - 1] = back[i, path[i]]
    out = np.empty(n)
    i = 0
    while i < n:
        j = i
        while j + 1 < n and path[j + 1] == path[i]:
            j += 1
        sel = vals[i:j + 1]
        sel = sel[np.abs(sel - C[path[i]]) < cap]
        out[i:j + 1] = np.median(sel) if len(sel) else C[path[i]]
        i = j + 1
    return out


# faster-whisper word starts land this much before the sub timing of a correctly timed
# line (calibrated on One Piece 001, first half, where the subs match the dub audio)
WHISPER_BIAS = -0.19


def refine_with_transcript(cues, chars, min_shift=0.15, win=7, bias=WHISPER_BIAS):
    """Shift cues so their text lines up with the transcript. Returns (cues, stats)."""
    if not chars or not cues:
        return cues, {"matched": 0}
    wtxt = "".join(c for c, _ in chars)
    wt = np.array([t for _, t in chars])
    norm = [_norm(c.text) for c in cues]
    stxt = "".join(norm)
    owner = np.concatenate([np.full(len(n), i) for i, n in enumerate(norm)]) if stxt else np.zeros(0, int)
    pos_in = np.concatenate([np.arange(len(n)) for n in norm]) if stxt else np.zeros(0, int)
    sm = difflib.SequenceMatcher(None, stxt, wtxt, autojunk=False)
    per_line = [[] for _ in cues]
    for a, b, size in sm.get_matching_blocks():
        if size < 2:  # single-char matches are mostly chance
            continue
        for k in range(size):
            i = owner[a + k]
            c = cues[i]
            L = max(1, len(norm[i]))
            pred = c.start + (pos_in[a + k] / L) * (c.end - c.start)
            per_line[i].append(wt[b + k] - pred)
    off = np.full(len(cues), np.nan)
    for i, v in enumerate(per_line):
        if len(v) >= 2 and len(v) >= 0.3 * len(norm[i]):
            off[i] = np.median(v)
    matched = ~np.isnan(off)
    if matched.sum() < 5:
        return cues, {"matched": int(matched.sum())}
    idx = np.flatnonzero(matched)
    vals = off[idx]
    levels = _levels(vals) - bias
    full = np.interp(np.arange(len(cues)), idx, levels)
    # snap to the level of the nearest matched line instead of interpolating across steps
    near = idx[np.clip(np.searchsorted(idx, np.arange(len(cues))), 0, len(idx) - 1)]
    full = levels[np.searchsorted(idx, near)]
    applied = np.where(np.abs(full) >= min_shift, full, 0.0)
    smooth = levels
    out = [Cue(c.start + d, c.end + d, c.text, c.raw) for c, d in zip(cues, applied)]
    stats = {"matched": int(matched.sum()), "lines": len(cues),
             "median_offset_ms": float(np.median(vals) * 1000),
             "shifted_lines": int((applied != 0).sum()),
             "max_shift_ms": float(np.abs(applied).max() * 1000),
             "residual_ms_p50": float(np.median(np.abs(vals - smooth)) * 1000),
             "offset_curve": [(float(cues[i].start), float(o)) for i, o in zip(idx, smooth)]}
    return out, stats
