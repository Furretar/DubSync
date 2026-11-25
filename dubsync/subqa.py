"""Subtitle check: compare a finished subtitle track with a Whisper transcript of the
audio it belongs to (both on the same timeline) and say whether it looks wrong.

  line match   share of subtitle lines whose text Whisper heard within a few seconds
               (lines where Whisper heard nothing, such as song lyrics, are not judged)
  coverage     share of transcribed speech that falls inside some subtitle's time
  duplicates   share of lines repeating the previous line's text

A low line match means wrong or garbled lines (subtitles of another episode, OCR junk);
low coverage means missing subtitles or a timing shift; duplicates mean a doubled track."""
import difflib

import numpy as np

from . import subs

WINDOW = 2.0        # seconds of slack around a line when looking for its words
PAD = 0.7           # seconds a subtitle may lead or trail its speech
MIN_LINE = 0.60     # below: "check"
MIN_COVER = 0.70
MAX_DUP = 0.10


def _hit(line, heard):
    """Share of a line's characters found (in runs of 2+) in what Whisper heard."""
    if not line or not heard:
        return 0.0
    if len(line) <= 2:
        return 1.0 if line in heard else 0.0
    sm = difflib.SequenceMatcher(None, line, heard, autojunk=False)
    return sum(b.size for b in sm.get_matching_blocks() if b.size >= 2) / len(line)


def check(cues, chars, keep_lines=40):
    """cues: subs.Cue list; chars: [(char, time_s)] from subs.transcribe. Returns a dict
    with the three ratios, a verdict ('ok'/'check'/'no transcript'), the reasons and the
    worst lines (time, text, what was heard there) for a person to look at."""
    if not chars:
        return {"verdict": "no transcript"}
    norm = [subs._norm(c.text) for c in cues]
    idx = [i for i, n in enumerate(norm) if n]
    if not idx:
        return {"verdict": "check", "reasons": ["no subtitle text"], "lines": 0}
    wt = np.array([t for _, t in chars])
    wc = "".join(subs._norm(c) or " " for c, _ in chars)   # one slot per transcript char
    scores, bad = [], []
    for i in idx:
        c = cues[i]
        a, b = np.searchsorted(wt, c.start - WINDOW), np.searchsorted(wt, c.end + WINDOW)
        heard = wc[a:b].replace(" ", "")
        if len(heard) < 2:
            continue        # Whisper heard nothing here (songs, music): no evidence either way
        s = _hit(norm[i], heard)
        scores.append(s)
        if s < 0.5:
            bad.append((s, c.start, c.text.replace("\n", " / "), heard[:40]))
    scores = np.array(scores)
    line_match = float((scores >= 0.5).mean()) if len(scores) else 1.0
    # coverage: transcript chars inside some cue (with padding)
    st = np.array([cues[i].start - PAD for i in idx])
    en = np.array([cues[i].end + PAD for i in idx])
    order = np.argsort(st)
    st, en = st[order], np.maximum.accumulate(en[order])
    k = np.searchsorted(st, wt, side="right") - 1
    inside = (k >= 0) & (wt <= en[np.clip(k, 0, None)])
    speech = np.array([ch.strip() != "" and subs._norm(ch) != "" for ch, _ in chars])
    coverage = float(inside[speech].mean()) if speech.any() else 0.0
    dup = sum(1 for p, q in zip(idx[:-1], idx[1:]) if norm[p] == norm[q]
              and cues[q].start - cues[p].end < 1.0) / max(1, len(idx))
    reasons = []
    if line_match < MIN_LINE:
        reasons.append(f"only {line_match:.0%} of lines heard in the audio")
    if coverage < MIN_COVER:
        reasons.append(f"only {coverage:.0%} of speech has a subtitle")
    if dup > MAX_DUP:
        reasons.append(f"{dup:.0%} of lines repeat the previous one")
    bad.sort(key=lambda x: x[1])
    return {"verdict": "check" if reasons else "ok", "reasons": reasons, "lines": len(idx), "judged": len(scores),
            "line_match": round(line_match, 3), "coverage": round(coverage, 3), "duplicates": round(dup, 3),
            "bad_lines": [{"t": round(t, 2), "text": txt, "heard": h, "score": round(s, 2)}
                          for s, t, txt, h in bad[:keep_lines]], "bad_count": len(bad)}


HOLE = 20.0   # s of the episode without dub audio worth reporting


def holes(mapping, min_len=HOLE):
    """Stretches of the reference (seconds) that no dub segment covers: the finished track
    has Japanese fill (or silence) there instead of the dub. mapping: Mapping or its dict."""
    segs = mapping["segments"] if isinstance(mapping, dict) else [s.__dict__ for s in mapping.segments]
    dur = mapping["ref_duration"] if isinstance(mapping, dict) else mapping.ref_duration
    spans = sorted((s["ref_start"], s["ref_end"]) for s in segs)
    out, t = [], 0.0
    for a, b in spans:
        if a - t >= min_len:
            out.append((round(t, 1), round(a, 1)))
        t = max(t, b)
    # the last minute is often credits/preview the dub release dropped: report it too,
    # but only when long
    if dur - t >= max(min_len, 60):
        out.append((round(t, 1), round(dur, 1)))
    return out


def short(q):
    """One-line summary for logs and tables."""
    if not q or q.get("verdict") == "no transcript":
        return "subs not checked" + (f"; {q['hole_s']:.0f} s without dub" if q and q.get("hole_s") else "")
    if q.get("verdict") == "ok":
        return f"subs ok ({q['line_match']:.0%} heard, {q['coverage']:.0%} covered)"
    return "subs CHECK: " + "; ".join(q.get("reasons", []))


MIN_CROSS = 0.30    # same-episode dubs share 0.37-0.95 of their bigrams; wrong pairings ~0.2


def _bigrams(text):
    s = subs._norm(text)
    return {s[i:i + 2] for i in range(len(s) - 1)}


def cross_dub(texts):
    """{'tw-ml': share} for every pair of dub transcripts: share of the smaller one's
    character bigrams found in the other."""
    B = {k: _bigrams(v) for k, v in texts.items()}
    keys = sorted(B)
    out = {}
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            if len(B[a]) > 100 and len(B[b]) > 100:
                out[f"{a}-{b}"] = round(len(B[a] & B[b]) / min(len(B[a]), len(B[b])), 3)
    return out


def dub_agreement(cross):
    """Best agreement of each dub with any other dub."""
    best = {}
    for pair, v in cross.items():
        for k in pair.split("-"):
            best[k] = max(best.get(k, 0.0), v)
    return best
