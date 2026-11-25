"""Project model behind the GUI: a Japanese release + any number of dubs (each with its
own files, pairing, language/naming and CC subtitle source) -> multi.MultiJob list."""
import json
import os
import re
from dataclasses import dataclass, field, asdict

from .library import episode_number, ep_label

VIDEO_EXT = (".mkv", ".mp4", ".avi", ".m4v", ".ts", ".webm")
AUDIO_EXT = VIDEO_EXT + (".mka", ".m4a", ".aac", ".opus", ".flac", ".wav", ".ac3", ".eac3", ".mp3")

# (label shown, track name, language code, CC subtitle name) - names follow the user's releases
LANG_PRESETS = [
    ("Mandarin (Taiwan)", "Mandarin (Taiwan)", "cmn", "Taiwan CHT (CC)"),
    ("Mandarin (Mainland)", "Mandarin (Mainland)", "cmn", "CHS (CC)"),
    ("Cantonese", "Cantonese", "yue", "Cantonese (CC)"),
    ("English", "English", "eng", "English (CC)"),
    ("Korean", "Korean", "kor", "Korean (CC)"),
    ("Custom", "", "und", ""),
]

SUB_MODES = [("none", "No subtitles"), ("folder", "Subtitle files in a folder"),
             ("embedded", "Embedded in the dub files"), ("hardsub", "Extract burned-in subtitles")]


@dataclass
class DubSource:
    label: str = "Dub #1"
    folder: str = ""
    preset: str = "Mandarin (Taiwan)"
    name: str = "Mandarin (Taiwan)"
    lang: str = "cmn"
    default: bool = False
    stream: int = 0
    pairing: str = "number"          # "number" (file names) or "audio" (fingerprints)
    sub_mode: str = "embedded"
    sub_folder: str = ""
    sub_stream: int = 0
    sub_name: str = "Taiwan CHT (CC)"
    whisper: bool = True
    overrides: dict = field(default_factory=dict)   # ref path -> [dub paths] set by hand

    def files(self):
        if not os.path.isdir(self.folder):
            return []
        return sorted(os.path.join(self.folder, f) for f in os.listdir(self.folder)
                      if f.lower().endswith(AUDIO_EXT) and not f.endswith(".part"))


@dataclass
class Project:
    series: str = ""
    ref_folder: str = ""
    out_folder: str = ""
    name_template: str = "{series} - {ep}"
    gap_fill: str = "ref"
    whisper_model: str = "small"
    dubs: list = field(default_factory=lambda: [DubSource()])

    # -------- files
    def ref_files(self):
        if not os.path.isdir(self.ref_folder):
            return []
        out = []
        for r, _, fs in os.walk(self.ref_folder):
            out += [os.path.join(r, f) for f in fs if f.lower().endswith(AUDIO_EXT) and not f.endswith(".part")]
        return sorted(out, key=_ref_sort_key)

    def out_name(self, ref):
        n = episode_number(os.path.basename(ref))
        m = re.search(r"S(\d+)E(\d+)", os.path.basename(ref))
        ep = ep_label(n) if n is not None else os.path.splitext(os.path.basename(ref))[0]
        if m and int(m.group(1)) == 0:
            mv = re.search(r"Movie (\d+)", os.path.basename(ref))
            ep = f"Movie {int(mv.group(1)):02d}" if mv else ep
        return self.name_template.format(series=self.series or "Episode", ep=ep)

    # -------- pairing
    def pair_by_number(self, dub):
        by = {}
        for f in dub.files():
            n = episode_number(os.path.basename(f))
            if n is not None:
                by.setdefault(n, f)
        rows = {}
        for r in self.ref_files():
            n = episode_number(os.path.basename(r))
            rows[r] = [by[n]] if n in by else []
        return rows

    def pair_by_audio(self, dub, cache_dir, progress=None):
        from . import pairing
        refs = self.ref_files()
        dubs = [(i, f) for i, f in enumerate(dub.files())]
        sigs = pairing.signatures(refs + [f for _, f in dubs], cache_dir, workers=4, progress=progress)
        m = pairing.match_sequence([(r, r) for r in refs], dubs, sigs)
        return {r: [p for _, p, _, _ in m.get(r, [])] for r in refs}

    def rows(self, cache_dir=None, progress=None):
        """[{ref, out, dubs: {label: [paths]}}]"""
        table = {}
        for d in self.dubs:
            if d.pairing == "audio" and cache_dir:
                pairs = self.pair_by_audio(d, cache_dir, progress)
            else:
                pairs = self.pair_by_number(d)
            pairs.update(d.overrides)
            table[d.label] = pairs
        return [{"ref": r, "out": self.out_name(r), "dubs": {d.label: table[d.label].get(r, []) for d in self.dubs}}
                for r in self.ref_files()]

    # -------- jobs
    def sub_spec(self, dub, path, hardsub_dir):
        if dub.sub_mode == "embedded":
            return f"embedded:{dub.sub_stream}"
        if dub.sub_mode == "folder":
            n = episode_number(os.path.basename(path))
            if os.path.isdir(dub.sub_folder):
                for f in os.listdir(dub.sub_folder):
                    if f.lower().endswith((".srt", ".ass")) and episode_number(f) == n:
                        return os.path.join(dub.sub_folder, f)
            return ""
        if dub.sub_mode == "hardsub":
            return os.path.join(hardsub_dir, os.path.splitext(os.path.basename(path))[0] + ".srt")
        return ""

    def jobs(self, rows, work_root, hardsub_dir):
        from .multi import MultiJob, Dub
        out = []
        for row in rows:
            dubs = []
            for d in self.dubs:
                paths = row["dubs"].get(d.label) or []
                if not paths:
                    continue
                dubs.append(Dub(label=re.sub(r"\W+", "", d.label.lower()) or "dub", paths=paths, name=d.name,
                                lang=d.lang, default=d.default, stream=d.stream,
                                sub_paths=[self.sub_spec(d, p, hardsub_dir) for p in paths] if d.sub_mode != "none" else [],
                                sub_name=d.sub_name))
            if dubs:
                out.append(MultiJob(row["out"], row["ref"], dubs, out_dir=self.out_folder,
                                    work_dir=os.path.join(work_root, re.sub(r'[\\/:*?"<>|]', "_", row["out"])),
                                    gap_fill=self.gap_fill, whisper_model=self.whisper_model,
                                    use_whisper=any(d.whisper for d in self.dubs)))
        return out

    # -------- persistence
    def save(self, path):
        json.dump(asdict(self), open(path, "w", encoding="utf-8"), indent=1, ensure_ascii=False)

    @staticmethod
    def load(path):
        d = json.load(open(path, encoding="utf-8"))
        d["dubs"] = [DubSource(**x) for x in d.get("dubs", [])]
        return Project(**d)


def _ref_sort_key(p):
    m = re.search(r"S(\d+)E(\d+)", os.path.basename(p))
    if m:
        return (0 if int(m.group(1)) > 0 else 1, int(m.group(1)), int(m.group(2)))
    n = episode_number(os.path.basename(p))
    return (0, 0, n if n is not None else 1e9)
