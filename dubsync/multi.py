"""One reference video + several dubs (e.g. Mandarin (Taiwan) and Mandarin (Mainland)),
each from one or more files, each with its own CC subtitles -> one MKV."""
import hashlib
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field

import numpy as np

from . import finecheck, refine, render, repair, subqa, subs, verify
from .align import align, Mapping
from .audio import decode, pick_stream, probe
from .languages import whisper_code

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass
class Dub:
    label: str                       # short id, e.g. "tw"
    paths: list                      # dub files, played back to back
    name: str = "Mandarin (Taiwan)"  # track name
    lang: str = "cmn"
    default: bool = False
    stream: int = 0                  # audio stream inside each dub file
    sub_paths: list = field(default_factory=list)   # per dub file: .srt path, "embedded:N", or ""
    sub_name: str = "Taiwan CHT (CC)"
    save_sub: bool = True            # also keep the subtitle file beside the output video


@dataclass
class MultiJob:
    name: str
    ref: str                         # video with the Japanese audio (also muxed into)
    dubs: list
    out_dir: str
    work_dir: str
    ref_langs: tuple = ("jpn", "ja", "jap")
    gap_fill: str = "ref"
    whisper_model: str = "small"
    use_whisper: bool = True
    overwrite: bool = False          # replace the reference file with the result (out_dir = its folder)
    track_edits: dict = field(default_factory=dict)   # the reference's own tracks ("Modify Old Tracks")
    to_srt: bool = False             # every text subtitle in the output as SRT
    layout: dict = None              # Manage Tracks: {"audio": [key], "subtitles": [key]} in output order


def _dump(obj, path, **kw):
    """Write JSON whole or not at all: a stopped run must not leave a broken file behind."""
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, **kw)
    os.replace(path + ".tmp", path)


def _key(*parts):
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:10]


def _sub_codec(path, k):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", f"s:{k}", "-show_entries", "stream=codec_name",
                        "-of", "csv=p=0", path], capture_output=True, text=True)
    return (r.stdout or "").strip().lower()


def _read_sub(path):
    """(cues, ass_doc or None): an ASS/SSA file keeps its format, anything else is SRT."""
    if path.lower().endswith((".ass", ".ssa")):
        return subs.read_ass(path)
    return subs.read_srt(path), None


def _piece_subs(path, spec, wd, tag):
    """(cues, ass_doc) for one dub file (embedded track or sidecar), in the file's own format:
    an embedded ASS track is copied out as ASS, not converted."""
    if not spec:
        return [], None
    if spec.startswith("embedded:"):
        k = int(spec.split(":")[1])
        ext = ".ass" if _sub_codec(path, k) in ("ass", "ssa") else ".srt"
        out = os.path.join(wd, f"{tag}.embedded{ext}")
        if not os.path.exists(out):
            cmd = ["ffmpeg", "-v", "error", "-y", "-i", path, "-map", f"0:s:{k}"]
            cmd += ["-c:s", "copy"] if ext == ".ass" else []
            r = subprocess.run(cmd + [out], capture_output=True)
            if r.returncode != 0:
                return [], None
        return _read_sub(out)
    return _read_sub(spec) if os.path.exists(spec) else ([], None)


class _Progress:
    """Emits "<step> NN%" for the running step, from real fractions where a step reports them
    and from an estimate of its length otherwise, so the bar never stands still."""

    def __init__(self, log):
        import threading
        self.log, self.lock, self.cur = log, threading.Lock(), None
        self.stop_ev = threading.Event()
        self.th = threading.Thread(target=self._tick, daemon=True)
        self.th.start()

    def step(self, label, name, expect_s=None):
        with self.lock:
            self.cur, self.t0, self.expect, self.f, self.last, self.lt = (label, name), time.time(), expect_s, 0.0, -1, 0
            self.real, self.t_real = 0.0, time.time()
        self._emit(0.0, force=True)

    def frac(self, f, real=True):
        with self.lock:
            if self.cur is None:
                return
            if real and f > self.real:
                self.real, self.t_real = f, time.time()
            if f <= self.f:
                return
            self.f = min(1.0, f)
        self._emit(self.f)

    def _emit(self, f, force=False):
        with self.lock:
            if self.cur is None:
                return
            pct, now = int(f * 100), time.time()
            if pct == self.last or (not force and now - self.lt < 0.4 and pct < 100):
                return
            self.last, self.lt = pct, now
            label, name = self.cur
        self.log(label, f"{name} {pct}%")

    def _tick(self):
        import math
        while not self.stop_ev.wait(0.5):
            with self.lock:
                if self.cur is None:
                    continue
                now = time.time()
                g = 0.95 * (1 - math.exp(-(now - self.t0) / self.expect)) if self.expect else 0.0
                # between real reports (a stage that cannot report) creep towards a quarter
                # of what is left, slower and slower, so the bar never stands still
                cap = self.real + (0.99 - self.real) * 0.5
                g = max(g, self.real + (cap - self.real) * (1 - math.exp(-(now - self.t_real) / 4)))
            self.frac(g, real=False)

    def close(self):
        self.stop_ev.set()
        with self.lock:
            self.cur = None


def process(job, progress=None, force=False):
    log = (lambda s, m: progress(s, m)) if progress else (lambda s, m: None)
    P = _Progress(log)
    try:
        return _process(job, log, P, force)
    finally:
        P.close()


def _process(job, log, P, force):
    t0 = time.time()
    os.makedirs(job.work_dir, exist_ok=True)
    os.makedirs(job.out_dir, exist_ok=True)
    cache = os.path.join(os.path.dirname(job.work_dir.rstrip("\\/")), "cache")
    ref_stream = pick_stream(job.ref, list(job.ref_langs))
    P.step("ref", "decoding")
    ref = decode(job.ref, stream=ref_stream, cache_dir=cache, progress=P.frac)
    report = {"name": job.name, "ref": job.ref, "dubs": {}}
    audios, subtracks, a_keys, s_keys = [], [], [], []
    heard = {}                       # dub label -> its transcript text (cross-dub check)
    for d in job.dubs:
        R = {"paths": d.paths}
        if not d.paths:              # subtitles only: already timed to the reference, muxed as they are
            sp = next((p for p in d.sub_paths if p and os.path.isfile(p)), "")
            R["subtitle"] = sp
            if sp:
                subtracks.append((sp, d.lang, d.sub_name, False)); s_keys.append(f"dub:{d.label}")
                if d.save_sub:
                    shutil.copyfile(sp, os.path.join(job.out_dir, f"{job.name}.{d.label}{os.path.splitext(sp)[1]}"))
            R["ok"] = bool(sp)
            if not sp:
                R["qa"] = {"verdict": "check", "reasons": ["no subtitle file for this episode"]}
            report["dubs"][d.label] = R
            continue
        P.step(d.label, "decoding")
        n_p = len(d.paths)
        parts = [decode(p, stream=d.stream, cache_dir=cache, progress=lambda f, k=k: P.frac((k + f) / n_p))
                 for k, p in enumerate(d.paths)]
        starts = np.cumsum([0] + [len(x) / 8000 for x in parts[:-1]])
        dub = np.concatenate(parts)
        mp_path = os.path.join(job.work_dir, f"mapping_{d.label}.json")
        if os.path.exists(mp_path) and not force:
            mapping = Mapping.from_dict(json.load(open(mp_path, encoding="utf-8")))
        else:
            P.step(d.label, "aligning", expect_s=len(dub) / 8000 * 0.08)
            mapping = align(ref, dub, fraction=lambda f: P.frac(0.8 * f))
            mapping = refine.correct(ref, dub, mapping, fraction=lambda f: P.frac(0.8 + 0.2 * f))
            mapping = refine.prefer_continuity(ref, dub, mapping, progress=lambda m: log(d.label, m))
            P.step(d.label, "repair", expect_s=20)
            # stretches the aligner lost although the dub has them
            mapping = repair.safe_fill(ref, dub, mapping, progress=lambda m: log(d.label, m))
            _dump(mapping.to_dict(), mp_path, indent=1)
        vr = verify.report(ref, dub, mapping)
        cuts = finecheck.report(ref, dub, mapping)
        R.update(mapping=mapping.to_dict(), verify={k: v for k, v in vr.items() if k != "curve"}, cuts=cuts,
                 ok=bool(vr.get("over_50ms", 1) == 0 and not any(c["fail"] for c in cuts)))
        mkey = _key(json.dumps(mapping.to_dict(), sort_keys=True), job.gap_fill, job.ref, "loud1")
        track = os.path.join(job.work_dir, f"dub_{d.label}_{mkey}.mka")
        if force or not os.path.exists(track) or not os.path.exists(track + ".json"):
            P.step(d.label, "rendering", expect_s=60)
            audio, rinfo = render.build_track(d.paths, mapping, ref_path=job.ref, ref_stream=ref_stream,
                                              fraction=lambda f: P.frac(0.85 * f),
                                              gap_fill=job.gap_fill, loudness_ref=(job.ref, 0), dub_stream=d.stream)
            render.encode(audio, track, fraction=lambda f: P.frac(0.85 + 0.15 * f))
            _dump(rinfo, track + ".json", indent=1)
            del audio
        R["render"] = json.load(open(track + ".json", encoding="utf-8"))
        audios.append((track, d.lang, d.name, d.default)); a_keys.append(f"dub:{d.label}")
        # CC subtitles: pieces shifted onto the joined dub timeline, then mapped and checked
        cues, docs = [], []
        for p, spec, st in zip(d.paths, d.sub_paths or [""] * len(d.paths), starts):
            piece, doc = _piece_subs(p, spec, job.work_dir, f"{d.label}_{os.path.basename(p)}")
            if doc:
                docs.append(doc)
            for c in piece:
                cues.append(subs.Cue(c.start + st, c.end + st, c.text, c.raw))
        ass = None if job.to_srt else subs.merge_ass_docs(docs)
        if ass:                      # ASS output: only events that came from an ASS file
            cues = [c for c in cues if c.raw is not None]
        elif docs:                   # ASS written as SRT: its line breaks, not its markup
            for c in cues:
                c.raw = None
        if cues:
            mapped = subs.apply_mapping(cues, mapping)
            final = mapped
            if job.use_whisper:
                tr = os.path.join(job.work_dir, f"transcript_{d.label}_{mkey}.json")
                if os.path.exists(tr):
                    chars = [tuple(x) for x in json.load(open(tr, encoding="utf-8"))]
                else:
                    P.step(d.label, "whisper")
                    chars = subs.transcribe(decode(track, sr=16000), job.whisper_model,
                                            language=whisper_code(d.lang), fraction=P.frac,
                                            model_dir=os.path.join(PROJECT, "work", "models"))
                    with open(tr + ".tmp", "w", encoding="utf-8") as fh:
                        json.dump(chars, fh, ensure_ascii=False)
                    os.replace(tr + ".tmp", tr)
                heard[d.label] = "".join(c for c, _ in chars)
                final, st_ = subs.refine_with_transcript(mapped, chars)
                R["subs"] = {k: v for k, v in st_.items() if k != "offset_curve"}
                R["qa"] = subqa.check(final, chars)
            ext = ".ass" if ass else ".srt"
            sp = os.path.join(job.work_dir, f"{job.name}.{d.label}{ext}")
            subs.write_ass(final, ass, sp) if ass else subs.write_srt(final, sp)
            if d.save_sub:                   # beside the video as well (it is muxed in either way)
                import shutil
                shutil.copyfile(sp, os.path.join(job.out_dir, os.path.basename(sp)))
            subtracks.append((sp, d.lang, d.sub_name, False)); s_keys.append(f"dub:{d.label}")
        # stretches of the episode with no dub audio (Japanese fill instead)
        q = R.setdefault("qa", {"verdict": "no transcript"})
        q["holes"] = subqa.holes(mapping)
        q["hole_s"] = round(sum(b - a for a, b in q["holes"]), 1)
        if q["hole_s"] >= subqa.HOLE:
            q["verdict"] = "check"
            q.setdefault("reasons", []).append(f"{q['hole_s']:.0f} s of the episode has no dub audio")
        report["dubs"][d.label] = R
    # two dubs of one episode share names and terms; one that shares little with the
    # others is probably another episode (a wrong pairing aligns on shared music)
    if len(heard) >= 2:
        cross = subqa.cross_dub(heard)
        report["cross_dub"] = cross
        for lab, best in subqa.dub_agreement(cross).items():
            if best < subqa.MIN_CROSS:
                q = report["dubs"][lab].setdefault("qa", {"verdict": "check"})
                q["verdict"] = "check"
                q.setdefault("reasons", []).append(
                    f"its speech shares only {best:.0%} with the other dub: probably another episode")
    if audios:
        P.step("mux", "writing mkv")
        out = os.path.join(job.out_dir, job.name + ".mkv")
        if job.overwrite:
            # the reference is read while muxing: write beside it, then replace it
            final, out = out, os.path.join(job.out_dir, job.name + ".dubsync-tmp.mkv")
        render.mux_multi(job.ref, audios, subtracks, out, fraction=P.frac, track_edits=job.track_edits,
                         to_srt=job.to_srt, work_dir=job.work_dir, layout=job.layout,
                         audio_keys=a_keys, sub_keys=s_keys)
        if job.overwrite:
            os.replace(out, final)
            if os.path.abspath(job.ref) != os.path.abspath(final):
                os.remove(job.ref)          # e.g. an .mp4 reference: the .mkv replaces it
            out = final
        report["output"] = out
    report["ok"] = all(r["ok"] for r in report["dubs"].values()) if report["dubs"] else False
    report["seconds"] = round(time.time() - t0)
    _dump(report, os.path.join(job.work_dir, "report.json"), indent=1, ensure_ascii=False)
    return report


def summary(r):
    parts = []
    for k, d in r.get("dubs", {}).items():
        if not d.get("mapping"):
            parts.append(f"{k}: subtitles" if d.get("subtitle") else k)
            continue
        v = d.get("verify", {})
        bad = sum(c["fail"] for c in d.get("cuts", []))
        s = f"{k}: {len(d['mapping']['segments'])} seg, max {v.get('max_ms', 0):.0f} ms" + (f", {bad} cuts OFF" if bad else "")
        if d.get("subs", {}).get("lines"):
            s += f", subs {d['subs']['matched']}/{d['subs']['lines']}"
        q = d.get("qa") or {}
        if q.get("verdict") == "check":
            s += " (" + "; ".join(q.get("reasons", [])) + ")"
        parts.append(s)
    bad_qa = any((d.get("qa") or {}).get("verdict") == "check" for d in r.get("dubs", {}).values())
    return " | ".join(parts) + ("" if r.get("ok") and not bad_qa else "  [CHECK]")
