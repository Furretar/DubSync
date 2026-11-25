"""One episode end to end: align -> verify -> render -> subtitles -> mux."""
import hashlib
import json
import os
import time
from dataclasses import dataclass, field

import numpy as np

from . import finecheck, refine, render, subs, verify
from .align import align, Mapping
from .audio import decode, pick_stream, ANALYSIS_SR

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass
class Job:
    name: str                    # e.g. "One Piece - 001"
    ref: str                     # file with the Japanese audio (video mkv or audio-only)
    dub: str                     # dub audio
    sub: str = ""                # dub subtitles (optional)
    video: str = ""              # video to mux into (defaults to ref when it has video)
    out_dir: str = ""
    work_dir: str = ""
    ref_langs: tuple = ("jpn", "ja", "jap")
    gap_fill: str = "ref"        # 'ref' or 'silence'
    whisper_model: str = "small"
    use_whisper: bool = True
    mux: bool = True
    dub_stream: int = 0          # audio stream of the dub file to use
    mux_style: dict = field(default_factory=dict)   # see render.FURRETAR_STYLE
    status: dict = field(default_factory=dict)


def _log(cb, stage, msg):
    if cb:
        cb(stage, msg)


def process(job, progress=None, force=False):
    t0 = time.time()
    wd = job.work_dir or os.path.join(PROJECT, "work", job.name)
    od = job.out_dir or os.path.join(PROJECT, "output")
    os.makedirs(wd, exist_ok=True)
    os.makedirs(od, exist_ok=True)
    cache = os.path.join(PROJECT, "work", "cache")
    report = {"name": job.name, "ref": job.ref, "dub": job.dub, "sub": job.sub}

    # 1. align
    mp_path = os.path.join(wd, "mapping.json")
    ref_stream = pick_stream(job.ref, list(job.ref_langs))
    T = {}
    tick = [time.time()]

    def lap(name):
        now = time.time(); T[name] = round(now - tick[0], 1); tick[0] = now

    _log(progress, "align", "decoding audio")
    ref = decode(job.ref, stream=ref_stream, cache_dir=cache)
    dub = decode(job.dub, stream=job.dub_stream, cache_dir=cache)
    if os.path.exists(mp_path) and not force:
        mapping = Mapping.from_dict(json.load(open(mp_path, encoding="utf-8")))
    else:
        mapping = align(ref, dub, progress=lambda m: _log(progress, "align", m))
        lap("align")
        mapping = refine.correct(ref, dub, mapping, progress=lambda m: _log(progress, "align", m))
        json.dump(mapping.to_dict(), open(mp_path, "w", encoding="utf-8"), indent=1)
    report["mapping"] = mapping.to_dict()

    # 2. independent verification
    _log(progress, "verify", "measuring residual offsets")
    lap("refine")
    vr = verify.report(ref, dub, mapping)
    lap("verify")
    report["verify"] = vr
    _log(progress, "verify", "fine check at the cuts")
    report["cuts"] = finecheck.report(ref, dub, mapping)
    lap("cutcheck")

    # 3. render the synced dub track
    mkey = hashlib.sha1((json.dumps(mapping.to_dict(), sort_keys=True) + "|loud1|" + job.gap_fill
                         + "|" + (job.video or job.ref)).encode()).hexdigest()[:10]
    track_path = os.path.join(wd, f"dub_synced_{mkey}.mka")
    if force or not os.path.exists(track_path):
        _log(progress, "render", "building synced track")
        parent = job.video or job.ref
        # loudness target: the parent file's first audio track (the Japanese one in Judas)
        track, rinfo = render.build_track(job.dub, mapping, ref_path=job.ref, ref_stream=ref_stream,
                                          gap_fill=job.gap_fill, loudness_ref=(parent, 0), dub_stream=job.dub_stream,
                                          progress=lambda m: _log(progress, "render", m))
        json.dump(rinfo, open(track_path + ".json", "w", encoding="utf-8"), indent=1)
        _log(progress, "render", "encoding opus")
        render.encode(track, track_path)
        lap("render")
        del track

    if os.path.exists(track_path + ".json"):
        report["render"] = json.load(open(track_path + ".json", encoding="utf-8"))

    # 4. subtitles
    sub_out = ""
    if job.sub:
        cues = subs.read_srt(job.sub)
        mapped = subs.apply_mapping(cues, mapping)
        final = mapped
        if job.use_whisper:
            mh = hashlib.sha1(json.dumps(mapping.to_dict(), sort_keys=True).encode()).hexdigest()[:10]
            tr_path = os.path.join(wd, f"transcript_{job.whisper_model}_{mh}.json")
            if os.path.exists(tr_path):
                chars = [tuple(x) for x in json.load(open(tr_path, encoding="utf-8"))]
            else:
                _log(progress, "subs", "transcribing synced dub with whisper")
                a16 = decode(track_path, sr=16000, channels=1)
                chars = subs.transcribe(a16, job.whisper_model,
                                        model_dir=os.path.join(PROJECT, "work", "models"),
                                        progress=lambda m: _log(progress, "subs", m))
                with open(tr_path + ".tmp", "w", encoding="utf-8") as fh:   # atomic: no half files
                    json.dump(chars, fh, ensure_ascii=False)
                os.replace(tr_path + ".tmp", tr_path)
            lap("whisper")
            final, st = subs.refine_with_transcript(mapped, chars)
            report["subs"] = st
        sub_out = os.path.join(od, job.name + ".zh-Hant.srt")
        subs.write_srt(final, sub_out)

    # 5. mux
    video = job.video or job.ref
    has_video = any(s.get("codec_type") == "video" for s in __import__("dubsync.audio", fromlist=["probe"]).probe(video)["streams"])
    if job.mux and has_video:
        _log(progress, "mux", "writing mkv")
        out_mkv = os.path.join(od, job.name + ".mkv")
        render.mux(video, track_path, sub_out or None, out_mkv, style=job.mux_style)
        lap("mux")
        report["output"] = out_mkv
    # drop tracks/transcripts from earlier mappings or settings
    keep = {os.path.basename(track_path), os.path.basename(track_path) + ".json"}
    if job.sub and job.use_whisper:
        keep.add(os.path.basename(tr_path))
    for f in os.listdir(wd):
        if f.startswith(("dub_synced_", "transcript_")) and f not in keep:
            try:
                os.remove(os.path.join(wd, f))
            except OSError:
                pass
    report["seconds"] = time.time() - t0
    report["timings"] = T
    report["ok"] = bool(vr.get("over_50ms", 1) == 0 and not any(c["fail"] for c in report.get("cuts", [])))
    json.dump(report, open(os.path.join(wd, "report.json"), "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    _log(progress, "done", summary(report))
    return report


def summary(r):
    v = r.get("verify", {})
    m = r.get("mapping", {})
    s = f"{len(m.get('segments', []))} segments, speed {m.get('speed', 0):.6f}"
    if "median_ms" in v:
        s += (f"; residual median {v['median_ms']:.0f} ms, p95 {v['p95_ms']:.0f} ms, "
              f"max {v['max_ms']:.0f} ms over {v['reliable']} checked windows")
    cuts = r.get("cuts")
    if cuts is not None:
        bad = sum(c["fail"] for c in cuts)
        s += f"; {len(cuts)} cuts checked fine-scale" + (f", {bad} OFF" if bad else ", all within 50 ms")
    if "subs" in r and r["subs"].get("matched"):
        s += f"; subs matched {r['subs']['matched']}/{r['subs'].get('lines', 0)}, shifted {r['subs'].get('shifted_lines', 0)}"
    return s
