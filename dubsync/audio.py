"""Audio decoding helpers (ffmpeg -> numpy), with an on-disk cache."""
import hashlib
import json
import os
import subprocess

import numpy as np

ANALYSIS_SR = 8000


def _cache_path(cache_dir, path, sr, channels, stream):
    st = os.stat(path)
    key = f"v2|{os.path.abspath(path)}|{st.st_size}|{st.st_mtime_ns}|{sr}|{channels}|{stream}"
    h = hashlib.sha1(key.encode()).hexdigest()[:16]
    return os.path.join(cache_dir, f"pcm_{h}_{sr}_{channels}.npy")


def probe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path],
        check=True, capture_output=True, text=True, encoding="utf-8").stdout
    return json.loads(out)


def audio_streams(path):
    """List of (index_within_audio, language, title, codec, channels)."""
    res = []
    for s in probe(path)["streams"]:
        if s.get("codec_type") != "audio":
            continue
        tags = s.get("tags", {})
        res.append({"a_index": len(res), "lang": tags.get("language", ""),
                    "title": tags.get("title", ""), "codec": s.get("codec_name"),
                    "channels": s.get("channels")})
    return res


def pick_stream(path, prefer_langs):
    """Index (among audio streams) of the first stream whose language is in prefer_langs."""
    streams = audio_streams(path)
    for lang in prefer_langs:
        for s in streams:
            if s["lang"].lower() == lang or lang in s["title"].lower():
                return s["a_index"]
    return 0


def stream_start(path, stream=0):
    """Container start time (s) of the stream-th audio stream (e.g. Judas JP audio
    starts at 1.001 s in its mkv)."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", f"a:{stream}", "-show_entries",
         "stream=start_time", "-of", "csv=p=0", path], capture_output=True, text=True, encoding="utf-8").stdout.strip()
    try:
        return float(out.splitlines()[0])
    except (ValueError, IndexError):
        return 0.0


def decode(path, sr=ANALYSIS_SR, channels=1, stream=0, cache_dir=None, progress=None):
    """Decode one audio stream to float32 (n,) or (n, channels), on the container
    clock: sample 0 is presentation time 0 (the stream's start delay is padded)."""
    cp = None
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
        cp = _cache_path(cache_dir, path, sr, channels, stream)
        if os.path.exists(cp):
            return np.load(cp, mmap_mode=None)
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-map", f"0:a:{stream}",
           "-ac", str(channels), "-ar", str(sr), "-f", "f32le", "-"]
    # read straight into one writable buffer: capture_output + .copy() held the audio twice
    # (a 24-minute episode at 48 kHz stereo is 550 MB)
    expect = 0
    if progress:                     # progress(fraction): bytes read against the stream's length
        try:
            expect = float(probe(path)["format"]["duration"]) * sr * 4 * channels
        except (KeyError, ValueError, subprocess.SubprocessError, OSError):
            expect = 0
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    buf = bytearray()
    while True:
        chunk = p.stdout.read(1 << 22 if progress else 1 << 24)
        if not chunk:
            break
        buf += chunk
        if expect:
            progress(min(1.0, len(buf) / expect))
    if p.wait() != 0:
        raise subprocess.CalledProcessError(p.returncode, cmd)
    x = np.frombuffer(buf, dtype=np.float32, count=len(buf) // 4)
    if channels > 1:
        x = x.reshape(-1, channels)
    lead = int(round(stream_start(path, stream) * sr))
    if lead > 0:
        x = np.concatenate([np.zeros((lead,) + x.shape[1:], np.float32), x])
    elif lead < 0:
        x = x[-lead:]
    if cp:
        tmp = cp + ".tmp.npy"
        np.save(tmp, x)
        os.replace(tmp, cp)
    return x
