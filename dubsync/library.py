"""Pair reference / dub / subtitle files by episode number."""
import os
import re

VIDEO_EXT = {".mkv", ".mp4", ".mka", ".avi", ".m4v", ".webm", ".ts"}
AUDIO_EXT = {".m4a", ".aac", ".mka", ".opus", ".flac", ".wav", ".mp3", ".ac3", ".eac3", ".mkv", ".mp4"}
SUB_EXT = {".srt", ".ass", ".ssa"}

_NUM = re.compile(r"(?<![\dxXhH])(\d{1,4}(?:\.5)?)(?![\d]|p|P|bit|BIT|fps|Hz|\.\d)")
_SKIP = {"1080", "720", "480", "2160", "264", "265"}


def episode_number(filename):
    """Best guess at the episode number in a file name (None if none)."""
    stem = os.path.splitext(os.path.basename(filename))[0]
    stem = re.sub(r"track ?\d+", " ", stem, flags=re.I)
    stem = re.sub(r"\b(?:x|h)\.?26[45]\b|\b10 ?bit\b|\b(?:19|20)\d\d\b(?=[\])])", " ", stem, flags=re.I)
    nums = [n for n in _NUM.findall(stem) if n not in _SKIP]
    if not nums:
        return None
    # "[001]" wins, then the first " - 001 - " (a title after it may hold numbers too:
    # "Naruto - 027 - The Chunin Exam Stage 2"), then " - 001" style, else the last number
    for pat in (r"\[(\d{1,4}(?:\.5)?)\]",):
        m = [x for x in re.findall(pat, stem) if x not in _SKIP]
        if m:
            return float(m[-1])
    m = re.search(r"\s-\s(?:E|EP)?(\d{1,4}(?:\.5)?)\s-\s", stem, flags=re.I)
    if m and m.group(1) not in _SKIP:
        return float(m.group(1))
    for pat in (r"[-_ ](?:E|EP|第)?(\d{1,4}(?:\.5)?)(?:話|集)?(?:\s|$|\[|\()",):
        m = re.findall(pat, stem, flags=re.I)
        m = [x for x in m if x not in _SKIP]
        if m:
            return float(m[-1])
    return float(nums[-1])


def scan(folder, exts):
    out = {}
    if not folder or not os.path.isdir(folder):
        return out
    for f in sorted(os.listdir(folder)):
        p = os.path.join(folder, f)
        if os.path.isfile(p) and os.path.splitext(f)[1].lower() in exts and not f.endswith(".part"):
            n = episode_number(f)
            if n is not None and n not in out:
                out[n] = p
    return out


def pair(ref_dir, dub_dir, sub_dir=None, video_dir=None):
    """List of dicts {ep, ref, dub, sub, video} for episodes that have ref and dub."""
    refs = scan(ref_dir, VIDEO_EXT | AUDIO_EXT)
    dubs = scan(dub_dir, AUDIO_EXT)
    subs = scan(sub_dir, SUB_EXT)
    vids = scan(video_dir, VIDEO_EXT) if video_dir else {}
    rows = []
    for ep in sorted(set(refs) | set(dubs)):
        rows.append({"ep": ep, "ref": refs.get(ep, ""), "dub": dubs.get(ep, ""),
                     "sub": subs.get(ep, ""), "video": vids.get(ep, "")})
    return rows


def ep_label(ep):
    return f"{int(ep):03d}" if float(ep).is_integer() else f"{ep:05.1f}"
