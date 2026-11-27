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
    preset: str = ""
    name: str = ""
    lang: str = ""                    # ISO 639-3; empty = not chosen yet
    default: bool = False
    audio_mode: str = "language"      # "language": first audio track with `lang`; "track": audio track `stream`
    stream: int = 0                   # audio track index (0 = first) for "track" mode
    pairing: str = "number"          # kept for old project files; pairing is by episode number
    sub_mode: str = "embedded"
    sub_folder: str = ""
    sub_stream: int = 0                # embedded subtitle track index (0 = first) for "track"
    sub_select: str = "language"       # embedded: "language" = first subtitle track in sub_lang; "track"
    sub_lang: str = ""
    sub_name: str = ""
    whisper: bool = True
    sub_separate: bool = False        # also save the synced subtitle file beside the output video
    overrides: dict = field(default_factory=dict)   # ref path -> [dub paths] set by hand
    sub_files: list = field(default_factory=list)   # subtitle files, row by row against dub_order()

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
    ref_skip: list = field(default_factory=list)    # reference files removed by hand (Delete key)
    ref_order: list = field(default_factory=list)   # reference files moved by hand (up/down)
    ref_added: list = field(default_factory=list)   # reference files dropped in (after the folder's files)
    ref_track_edits: dict = field(default_factory=dict)  # "Modify Old Tracks": track id -> changes
    subs_to_srt: bool = False                       # every text subtitle in the output as SRT
    track_layout: dict = field(default_factory=dict)  # Manage Tracks: {"audio"/"subtitles": [{"key", "on"}]}

    # -------- files
    def ref_files(self):
        out = []
        if os.path.isdir(self.ref_folder):
            for r, _, fs in os.walk(self.ref_folder):
                out += [os.path.join(r, f) for f in fs if f.lower().endswith(AUDIO_EXT) and not f.endswith(".part")]
        skip = set(self.ref_skip)
        out = sorted((p for p in out if p not in skip), key=_ref_sort_key)
        seen = set(out)
        out += [p for p in self.ref_added if p not in seen and p not in skip and os.path.isfile(p)]
        if self.ref_order:
            pos = {p: k for k, p in enumerate(self.ref_order)}
            out.sort(key=lambda p: pos.get(p, len(pos)))      # stable: new files keep their place at the end
        return out

    def out_name(self, ref):
        """Output name: the reference video's own file name."""
        return os.path.splitext(os.path.basename(ref))[0]

    @staticmethod
    def episode_of(ref):
        n = episode_number(os.path.basename(ref))
        return ep_label(n) if n is not None else ""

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
            pairs = self.pair_by_number(d)
            pairs.update(d.overrides)
            table[d.label] = pairs
        return [{"ref": r, "out": self.out_name(r), "dubs": {d.label: table[d.label].get(r, []) for d in self.dubs}}
                for r in self.ref_files()]

    # -------- jobs
    @staticmethod
    def pick_track(dub, tracks):
        """(index, track) of the audio track this dub uses in a file, or (None, None)."""
        if dub.audio_mode == "track":
            return (dub.stream, tracks[dub.stream]) if 0 <= dub.stream < len(tracks) else (None, None)
        if not dub.lang:
            return None, None
        for k, t in enumerate(tracks):
            if t.get("lang") == dub.lang:
                return k, t
        return None, None

    @staticmethod
    def pick_sub(dub, tracks):
        """(index, track) of the embedded subtitle track used in a file, or (None, None)."""
        if dub.sub_select == "track":
            k = dub.sub_stream
            return (k, tracks[k]) if 0 <= k < len(tracks) else (None, None)
        for k, t in enumerate(tracks):
            if dub.sub_lang and t.get("lang") == dub.sub_lang:
                return k, t
        return None, None

    @staticmethod
    def dub_order(dub, rows):
        """The dub's files in reference order: the left list of the subtitle tab."""
        out = []
        for r in rows:
            for p in r["dubs"].get(dub.label) or []:
                if p not in out:
                    out.append(p)
        return out

    @staticmethod
    def has_audio(dub, rows):
        """Whether any episode has a dub file for this track (no files = subtitles only)."""
        return any(r["dubs"].get(dub.label) for r in rows)

    @staticmethod
    def ref_episode(path):
        """Episode number of a file: "S01E012" first (subtitle releases), else the usual guess."""
        m = re.search(r"S(\d+)E(\d+)", os.path.basename(path), re.I)
        return int(m.group(2)) if m else episode_number(os.path.basename(path))

    def sub_only_map(self, dub, rows):
        """{ref path: subtitle file} for a track with no dub audio: its files are lined up with
        the reference episodes by episode number (they are already timed to the reference)."""
        by_ep = {}
        for p in dub.sub_files:
            n = self.ref_episode(p)
            if n is not None:
                by_ep.setdefault(n, p)
        return {r["ref"]: by_ep[self.ref_episode(r["ref"])]
                for r in rows if self.ref_episode(r["ref"]) in by_ep}

    def sub_spec(self, dub, path, hardsub_dir, sub_map=None):
        if dub.sub_mode == "embedded":
            return f"embedded:{dub.sub_stream}"
        if dub.sub_mode == "folder" and sub_map is not None and dub.sub_files:
            return sub_map.get(path, "")     # the row the user lined up for this dub file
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

    @staticmethod
    def dub_key(d):
        return "dub:" + (re.sub(r"\W+", "", d.label.lower()) or "dub")

    def output_layout(self, rows=()):
        """Enabled tracks in output order, or None (default order) when never arranged."""
        if not self.track_layout:
            return None
        out = {kind: [e["key"] for e in self.track_layout.get(kind, []) if e.get("on", True)]
               for kind in ("audio", "subtitles")}
        with_audio = {d.label for d in self.dubs if not rows or self.has_audio(d, rows)}
        for kind in out:                 # dubs added since: on, after the others
            known = {e["key"] for e in self.track_layout.get(kind, [])}
            out[kind] += [self.dub_key(d) for d in self.dubs
                          if self.dub_key(d) not in known
                          and ((kind == "subtitles" and d.sub_mode != "none") or d.label in with_audio)]
        return out

    def sub_paths(self, d, paths, hardsub_dir, sub_map, subs_of=None):
        if d.sub_mode == "none":
            return []
        if d.sub_mode == "embedded" and subs_of is not None:
            out = []
            for p in paths:
                k, _ = self.pick_sub(d, subs_of(p))
                out.append(f"embedded:{k}" if k is not None else "")
            return out
        return [self.sub_spec(d, p, hardsub_dir, sub_map) for p in paths]

    def jobs(self, rows, work_root, hardsub_dir, tracks_of=None, subs_of=None):
        """tracks_of(path) -> the file's audio tracks (languages.audio_tracks): picks each file's
        track by language or number; a dub with no matching track is left out of that episode.
        A track with no dub files carries subtitles only: those are timed to the reference and
        muxed as they are, lined up with the episodes by number."""
        from .multi import MultiJob, Dub
        out = []
        maps = {d.label: dict(zip(self.dub_order(d, rows), d.sub_files)) for d in self.dubs}
        only = {d.label: self.sub_only_map(d, rows) for d in self.dubs
                if d.sub_mode == "folder" and not self.has_audio(d, rows)}
        for row in rows:
            dubs = []
            for d in self.dubs:
                lab = re.sub(r"\W+", "", d.label.lower()) or "dub"
                paths = row["dubs"].get(d.label) or []
                if not paths:
                    sp = only.get(d.label, {}).get(row["ref"])
                    if sp:                   # subtitles only: no dub audio to sync or check
                        dubs.append(Dub(label=lab, paths=[], name=d.sub_name or d.name.strip(),
                                        lang=d.sub_lang or d.lang or "und", default=False,
                                        sub_paths=[sp], sub_name=d.sub_name, save_sub=d.sub_separate))
                    continue
                stream, lang, name = d.stream, d.lang or "und", d.name.strip()
                if tracks_of is not None:
                    k, t = self.pick_track(d, tracks_of(paths[0]))
                    if k is None:
                        continue
                    stream = k
                    if d.audio_mode == "track":
                        lang = t.get("lang") or d.lang or "und"
                    name = name or t.get("title", "")      # blank: keep the dub track's own name
                dubs.append(Dub(label=lab, paths=paths, name=name,
                                lang=lang, default=d.default, stream=stream,
                                sub_paths=self.sub_paths(d, paths, hardsub_dir, maps[d.label], subs_of),
                                sub_name=d.sub_name, save_sub=d.sub_separate))
            if dubs:
                out.append(MultiJob(row["out"], row["ref"], dubs, out_dir=self.out_folder or os.path.dirname(row["ref"]),
                                    overwrite=not self.out_folder, to_srt=self.subs_to_srt,
                                    layout=self.output_layout(rows),
                                    work_dir=os.path.join(work_root, re.sub(r'[\\/:*?"<>|]', "_", row["out"])),
                                    gap_fill=self.gap_fill, whisper_model=self.whisper_model,
                                    use_whisper=any(d.whisper for d in self.dubs)))
        return out

    # -------- persistence
    def save(self, path):
        json.dump(asdict(self), open(path, "w", encoding="utf-8"), indent=1, ensure_ascii=False)

    @staticmethod
    def load(path):
        """Unknown keys (from older or newer versions) are ignored."""
        d = json.load(open(path, encoding="utf-8"))
        dk = set(DubSource.__dataclass_fields__)
        for x in d.get("dubs", []):
            x.setdefault("sub_select", "track")     # older projects chose the track by number
        d["dubs"] = [DubSource(**{k: v for k, v in x.items() if k in dk}) for x in d.get("dubs", [])] or [DubSource()]
        return Project(**{k: v for k, v in d.items() if k in Project.__dataclass_fields__})


def natural_key(p):
    """Alphabetical, with numbers in numeric order (2 before 10)."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", os.path.basename(p))]


def media_in(paths, exts=AUDIO_EXT):
    """Files of the given types among dropped paths (folders: their files), in natural order."""
    out = []
    for p in paths:
        if os.path.isdir(p):
            out += sorted((os.path.join(p, f) for f in os.listdir(p) if f.lower().endswith(exts)
                           and not f.endswith(".part")), key=natural_key)
        elif p.lower().endswith(exts) and os.path.isfile(p):
            out.append(p)
    out = list(dict.fromkeys(out))          # each file once
    return sorted(out, key=natural_key) if all(not os.path.isdir(p) for p in paths) else out


def _ref_sort_key(p):
    m = re.search(r"S(\d+)E(\d+)", os.path.basename(p))
    if m:
        return (0 if int(m.group(1)) > 0 else 1, int(m.group(1)), int(m.group(2)))
    n = episode_number(os.path.basename(p))
    return (0, 0, n if n is not None else 1e9)
