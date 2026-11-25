**English** | [日本語](README.ja.md)

# DubSync: burned-in subtitle extraction and dub syncing

DubSync replaces Hardsub-Extract-OCR. It does two things:

1. **Extracts burned-in (hardcoded) subtitles to SRT** without VideoSubFinder. It finds
   the subtitle area by itself, so there are no crop values to tune, and reads the text
   with Google Lens (Google Cloud Vision) through [Chrome Lens Py](https://github.com/bropines/chrome-lens-py).
2. **Syncs a dub onto another release of the same show**: the dubbed audio track and
   its subtitles are placed on the timeline of, for example, a Japanese Blu-ray encode,
   and muxed into one MKV with the original video and audio. Several dubs can go into
   one file (e.g. Mandarin (Taiwan) and Mandarin (Mainland)).

Main purpose: Mandarin subtitles for MPVacious dictionary lookups and subs2srs.
Archive of finished subtitles: https://github.com/Furretar/Mandarin-Subtitles-Archive.
The previous VideoSubFinder workflow is kept in [`legacy/`](legacy/).

## Installation (Windows)

1. Download this repository and extract it anywhere.
2. Install [Python](https://www.python.org/) 3.11 or newer, [ffmpeg](https://ffmpeg.org/)
   and [MKVToolNix](https://mkvtoolnix.download/), and make sure `ffmpeg`, `ffprobe` and
   `mkvmerge` are on PATH.
3. Run `01 InstallRequirements.bat`.

An NVIDIA GPU speeds up the Whisper step of dub syncing; everything also runs on the CPU.

## Extracting burned-in subtitles

Put the videos in `PutVideosInHere/` and run `PutVideosInHere/ExtractHardsubs.bat`.
Each video becomes `PutVideosInHere/output/<video name>.srt`. Videos that already have
an SRT are skipped, so the batch can be stopped and started again.

From a terminal:

```
python tools/hsocr_batch.py VIDEO_FOLDER OUTPUT_FOLDER --workers 3
python -m dubsync.hsocr VIDEO_OR_FOLDER OUTPUT_FOLDER
```

`--workers` is how many videos are processed at once (each keeps about 4 CPU threads busy).

### How it works

1. **Calibration**: about 100 frames from across the video show where the subtitles
   are (a band of rows that lights up in many frames) and whether they are light text
   with a dark border or the reverse.
2. **Detection**: the subtitle band is decoded with ffmpeg and every second frame gets a
   text mask (bright strokes next to dark outline). Pixels lit in most of the episode
   (a channel logo) are ignored. A subtitle starts when the mask appears or changes and
   ends when it disappears, so timings are accurate to a frame or two. Two mask variants
   (with and without a stroke-width test) run side by side and their results are merged,
   because each misses lines the other finds.
3. **OCR**: each subtitle is cropped from a median of several of its frames, the crops are
   stitched into large images, and Google Lens reads them in parallel.
4. **Cleanup**: noise is removed relative to the episode's own script (detected
   automatically, so any language works), duplicate readings are merged, and captions
   that stay on screen (scoreboards, name cards) are kept once instead of on every line.
   Japanese lines such as song lyrics are kept.

Measured on 15 dubbed episodes (Chinese), against a Whisper transcript of the audio:
recall 86.9% / precision 70.6%, against VideoSubFinder + the same OCR at 86.3% / 71.8%.
Lower precision mostly comes from on-screen text that is not spoken (credits, lyrics).
A 480p episode takes about 30-60 seconds.

## Syncing a dub (GUI)

Run `02 RunDubSync.bat`.

- **Japanese**: the folder with the release whose video and audio are kept.
- **Dubs**: one or more dub folders. Episodes are paired by their numbers; any pairing
  can be changed by hand.
- **Subtitles**: per dub, the dub's subtitles come from SRT files, from a track inside the
  dub files, or are extracted from the dub's burned-in subtitles.
- **Sync && Mux**: processes the selected episodes. With **Parallel processing** checked,
  several episodes run at once (as many as the CPU and free memory allow, about 3.5 GB
  each). The **Accuracy** tab shows how well each part of the episode lines up.
- **Check**: lists finished episodes that need a look (see below).

From a terminal: `python -m dubsync one --ref JP.mkv --dub DUB.mkv --sub DUB.srt --name "Show - 01"`
or `python -m dubsync batch --ref JP_FOLDER --dub DUB_FOLDER --sub SUB_FOLDER --out OUTPUT`.

### How the audio is synced

A dub replaces the voices but keeps the music and sound effects, so those are matched.

1. **Fingerprints**: pairs of spectral peaks from both tracks (Shazam style).
2. **Speed**: every common frame-rate ratio (23.976 / 24 / 25 / 29.97, 1000/1001), as a
   resample (PAL speed-up) or a time stretch, then refined to catch slow drift.
3. **Segments**: each stretch of the dub gets an offset, or is marked as not in the
   reference. This handles different starts, commercial breaks, cut or added scenes and
   different openings.
4. **Sample-accurate offsets** by cross-correlation (GCC-PHAT), then a correction pass that
   splits off any stretch measured to be more than 30 ms off.
5. **Gap repair**: stretches of the episode the first pass could not place are aligned
   again on their own and filled where the audio confirms it.
6. Moments with no dub audio are filled with the reference audio, EQ'd and gain-matched to
   the dub. The dub is normalised to the reference's loudness (ITU-R BS.1770).

### Subtitles

The dub's subtitles are moved through the same mapping (lines from parts of the dub that
are not in the episode are dropped), then Whisper transcribes the synced dub and the
subtitle timings are corrected to match the speech.

### Automatic checks

Every episode gets a report:

- **Timing**: the synced dub is cross-correlated with the reference in short windows;
  an episode passes when no measured window is more than 50 ms off. Cuts between
  segments are checked again at a finer scale.
- **Missing dub audio**: stretches longer than 20 seconds with no dub audio.
- **Subtitles vs. speech**: the share of subtitle lines Whisper heard, the share of speech
  that has a subtitle, and repeated lines.
- **Dubs disagree**: when two dubs of one episode share little of their speech, one is
  probably a different episode (a wrong pairing).

The results are shown in the GUI's **Check** tab and saved in each episode's `report.json`.

## SUP to PNG
- SUP files must not have special/chinese characters in the file name
- originally from: https://github.com/mjuhasz/BDSup2Sub

## SUB to SUP
- originally from: https://www.videohelp.com/software/BDSup2Sub

# Links
<a href="https://nyaa.si/user/Furretar" target="_blank">
  <img src="https://github.com/user-attachments/assets/bf0a6f97-e1d4-417e-b887-a323cb2f3390" height="50px" title="Nyaa">
</a>
<a href="https://www.youtube.com/@furretar6484" target="_blank">
  <img src="https://github.com/gauravghongde/social-icons/blob/master/SVG/Color/Youtube.svg" height="50px" title="YouTube">
</a>

Discord: furretar

# Note

If you'd rather use a locally hosted OCR than Google Lens, consider
[RapidVideOCR Desktop](https://github.com/SWHL/RapidVideOCRDesktop) (PaddleOCR).
