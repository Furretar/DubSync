"""ISO 639-3 languages (the full SIL table, bundled as iso639_3.tsv) for audio and
subtitle track codes. Codes from files (ISO 639-2/B like "chi", or 639-1 like "zh") are
mapped to their ISO 639-3 code."""
import os
import subprocess
from functools import lru_cache

TABLE_URL = "https://iso639-3.sil.org/code_tables/639/data/all"


@lru_cache(maxsize=1)
def _table():
    names, alias = {}, {}
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "iso639_3.tsv")
    for line in open(path, encoding="utf-8"):
        if line.startswith("#") or not line.strip():
            continue
        code, b, t, one, name = line.rstrip("\n").split("\t")
        names[code] = name
        for a in (b, t, one):
            if a:
                alias.setdefault(a, code)
    return names, alias


def whisper_code(code):
    """Whisper's language code (ISO 639-1) for an ISO 639 code; None = let Whisper detect it."""
    c = normalize(code)
    if not c:
        return None
    if c in ("zho", "cmn", "yue", "wuu", "nan", "hak", "cdo", "cjy", "hsn", "gan"):
        return "zh"                  # Chinese varieties: one Whisper language
    for line in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "iso639_3.tsv"), encoding="utf-8"):
        f = line.rstrip("\n").split("\t")
        if len(f) == 5 and f[0] == c:
            return f[3] or None
    return None


def languages():
    """[(code, name)] sorted by name."""
    names, _ = _table()
    return sorted(names.items(), key=lambda x: x[1].lower())


def normalize(code):
    """ISO 639-3 code for a 639-1/2/3 code, or None if unknown ("und" and "" count as unknown)."""
    code = (code or "").strip().lower()
    if not code or code in ("und", "mis", "mul", "zxx"):
        return None
    names, alias = _table()
    if code in names:
        return code
    return alias.get(code)


def name(code):
    return _table()[0].get(normalize(code) or "", "")


def first_audio_language(path):
    """ISO 639-3 code of the first audio track of a media file (None if untagged)."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                              "stream_tags=language", "-of", "csv=p=0", path],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return normalize(out.strip().splitlines()[0] if out.strip() else "")


def stream_tracks(path, kind="a"):
    """[{"lang": ISO 639-3 or "", "raw": tag as written, "title": track name}] for each track of
    one kind ("a" audio, "s" subtitles) of a media file, in order (index 0 = the first)."""
    import json
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", kind, "-show_entries",
                              "stream=index:stream_tags=language,title", "-of", "json", path],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60).stdout
        streams = json.loads(out or "{}").get("streams", [])
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    res = []
    for st in streams:
        tags = {k.lower(): v for k, v in (st.get("tags") or {}).items()}
        raw = tags.get("language", "")
        res.append({"lang": normalize(raw) or "", "raw": raw, "title": tags.get("title", "")})
    return res


def audio_tracks(path):
    return stream_tracks(path, "a")


def subtitle_tracks(path):
    return stream_tracks(path, "s")
