**English** | [日本語](README.ja.md)

## Introduction

DubSync automates the process of syncing dubbed audio tracks and extracting hard subtitles.

It uses music and sound effects to fingerprint sections of audio and sync them to another language track with high accuracy. Hardsubs are automatically detected, extracted, and OCR'd with Google Lens, using [Chrome Lens Py](https://github.com/bropines/chrome-lens-py).

I mainly use it to make Mandarin dubs of anime with matching subtitles, for dictionary lookups and sentence mining. All finished subtitles are stored in the [Mandarin Subtitles Archive](https://github.com/Furretar/Mandarin-Subtitles-Archive), and the finished releases are uploaded to [nyaa](https://nyaa.si/user/Furretar).

---

## Contact

Add `furretar` on Discord.

---

## Installation

### Windows

1. Download this repository and extract it anywhere.
2. Install [Python](https://www.python.org/) 3.11 or newer, [ffmpeg](https://ffmpeg.org/), and [MKVToolNix](https://mkvtoolnix.download/). `ffmpeg`, `ffprobe`, and `mkvmerge` must be on PATH.
3. Run `01 InstallRequirements.bat`. This will also create a `DubSync` shortcut.

### Linux

If you use Nix, just run `./run.sh`. It opens the GUI inside `shell.nix`, which contains every dependency.

Otherwise, install Python 3.11 or newer, ffmpeg, and mkvtoolnix, then run:

```
pip install -r requirements.txt
python DubSyncGUI.py
```

An NVIDIA GPU makes the Whisper step much faster, but everything also runs on the CPU.

---

## Usage

### Step 1: Choosing Files

Open the GUI with the `DubSync` shortcut, `./run.sh`, or `python DubSyncGUI.py`.

#### Japanese

The `Japanese` folder is the release you want to keep the video and audio from, usually a Blu-ray encode like [Judas](https://nyaa.si/user/Judas). Every track in it is kept, and the dubs are added on top.

#### Dubs

You can add one or more folders of dubbed episodes under `Dubs`. Episodes are paired by the numbers in their filenames, and any pairing can be changed by hand if it's wrong.

Multiple dubs can be synced into the same file, for example `Mandarin (Taiwan)` and `Mandarin (Mainland)`. If two dubs of the same episode share very little of their speech, one of them is probably the wrong episode, and it will show up in the `Check` tab.

#### Subtitles

Each dub's subtitles can come from:

1. SRT files in a folder, matched to the episodes by number
2. A subtitle track inside the dub files
3. The dub's burned-in subtitles, which are extracted while syncing

### Step 2: Syncing

Click `Sync && Mux` to process the selected episodes. With `Parallel processing` checked, several episodes run at once, each one uses about 3.5 GB of memory.

The `Accuracy` tab shows how well each part of an episode lines up. Every finished episode is checked automatically, and the ones that need a look are listed in the `Check` tab (see Automatic Checks below).

It can also be run from a terminal:

```
python -m dubsync one --ref JP.mkv --dub DUB.mkv --sub DUB.srt --name "Show - 01"
python -m dubsync batch --ref JP_FOLDER --dub DUB_FOLDER --sub SUB_FOLDER --out OUTPUT
```

### Extracting Hardsubs Only

If you only want the subtitles, you can extract them without syncing:

```
python tools/hsocr_batch.py VIDEO_FOLDER OUTPUT_FOLDER --workers 3
python -m dubsync.hsocr VIDEO_OR_FOLDER OUTPUT_FOLDER
```

Each video becomes `OUTPUT_FOLDER/<video name>.srt`. Videos that already have an SRT are skipped, so you can stop a batch and start it again later. `--workers` sets how many videos are processed at once, each one uses about 4 CPU threads.

---

## How It Works

### Audio Track Syncing

A dub replaces the voices, but the music and sound effects are usually kept the same. DubSync matches those instead of the speech, so it works for any language.

1. Pairs of spectral peaks are fingerprinted from both tracks, similar to how Shazam works.
2. Every common frame rate ratio (23.976, 24, 25, 29.97) is tried, both as a resample and as a time stretch, then refined to catch slow drift. PAL releases are sped up 4%, so this happens a lot with older dubs.
3. Each section of the dub gets its own offset, or is marked as not in the episode. This handles different starts, commercial breaks, cut or added scenes, and different openings.
4. Offsets are measured down to the sample with cross-correlation (GCC-PHAT). Any section that is more than 30 ms off is split off and fixed separately.
5. Sections the first pass couldn't place are aligned again on their own.
6. Moments with no dub audio are filled with the original audio, EQ'd and volume matched to the dub, so there is no silence. The dub is also normalized to the original's loudness.

The dub's subtitles go through the same mapping, and lines from parts of the dub that aren't in the episode are dropped. [Whisper](https://github.com/openai/whisper) then transcribes the synced dub, and the subtitle timings are corrected to match the speech.

### Hardsub Extraction

1. About 100 frames from across the video are used to find where the subtitles are, and whether they are light text with a dark border or the reverse. There are no crop values to tune.
2. Every second frame of the subtitle area gets a text mask. Anything that stays lit for most of the episode, like a channel logo, is ignored. A subtitle starts when the mask appears or changes, and ends when it disappears, so timings are accurate to a frame or two.
3. Each subtitle is cropped from several of its frames, the crops are stitched into large images, and Google Lens reads them in parallel.
4. Noise is removed based on the episode's own script, so any language works. Duplicate lines are merged, and text that stays on screen, like name cards, is only kept once.

I tested it on 15 Chinese dubbed episodes against a Whisper transcript of the audio. It found 86.9% of the lines with 70.6% precision, VideoSubFinder with the same OCR got 86.3% and 71.8%. Most of the lower precision comes from on-screen text that isn't spoken, like credits and lyrics. A 480p episode takes about 30 to 60 seconds.

### Automatic Checks

Every episode gets a `report.json`, which is shown in the `Check` tab. These are also used for the timeline in the GUI, so you can see exactly where each cut was made.

1. Timing: the synced dub is compared with the original in short windows. An episode passes if nothing is more than 50 ms off.
2. Missing dub audio: anything longer than 20 seconds with no dub audio.
3. Subtitles vs. speech: how many subtitle lines Whisper heard, how much speech has a subtitle, and repeated lines.
4. Dubs disagree: if two dubs of the same episode share little of their speech, one of them is probably the wrong episode.

---

## Links

<a href="https://nyaa.si/user/Furretar" target="_blank">
  <img src="https://github.com/user-attachments/assets/bf0a6f97-e1d4-417e-b887-a323cb2f3390" height="50px" title="Nyaa">
</a>
<a href="https://www.youtube.com/@furretar6484" target="_blank">
  <img src="https://github.com/gauravghongde/social-icons/blob/master/SVG/Color/Youtube.svg" height="50px" title="YouTube">
</a>

If you'd rather use a locally hosted OCR than Google Lens, consider [RapidVideOCR Desktop](https://github.com/SWHL/RapidVideOCRDesktop) (PaddleOCR).

---
