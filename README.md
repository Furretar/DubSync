**English** | [日本語](README.ja.md)

## Introduction

DubSync automates the process of syncing dubbed audio tracks and extracting hard subtitles.

It uses music and sound effects to fingerprint sections of audio and sync them to another language track with high accuracy. Hardsubs are automatically detected, extracted, and OCR'd with Google Lens, using [Chrome Lens Py](https://github.com/bropines/chrome-lens-py).

Finished subtitles for Mandarin are stored in the [Mandarin Subtitles Archive](https://github.com/Furretar/Mandarin-Subtitles-Archive).

---

## Installation

### Windows

1. Download this repository and extract it anywhere.
2. Install [Python](https://www.python.org/) 3.11 or newer, [ffmpeg](https://ffmpeg.org/), and [MKVToolNix](https://mkvtoolnix.download/). `ffmpeg`, `ffprobe`, and `mkvmerge` must be on PATH.
3. Run `01 InstallRequirements.bat`. This will also create a `DubSync` shortcut.

### Linux

Install Python 3.11 or newer, ffmpeg, and mkvtoolnix, then run:

```
pip install -r requirements.txt
python DubSyncGUI.py
```

An NVIDIA GPU makes the Whisper step much faster, but everything also runs on the CPU.

---

## How to use

#### Reference Video
The video track for the final output is set in the `Reference Video` section. You can drag in the video files you want to sync your dubbed audio to. 

#### Dubs Video/Audio
The dubbed audio tracks are set in the `Dubs Video/Audio` tab. You can drag in your dub files, either video or audio files. Or, you can choose a folder with the `Open Directory` button, or by pasting a directory into the `Choose a folder...` text box.

- If your dubbed video files have multiple tracks, you can select a specific track by entering its `Language Code` or `Audio Track` number. If your language isn't listed in the drop down, you must use its language code. The `Code` must be in [ISO 639-3](https://iso639-3.sil.org/code_tables/639/data/all) format. You can see which track is currently selected under the `Audio track used` column.

- If you have another dub you want to sync at the same time, you can click the `New Track 1` drop down in the top left, and click `+Add Track`.

#### Subtitles
The subtitle tracks are set in the `Subtitles` section. You can set the track's name and language code in the final output.
- If your subtitles are burned-in hardsubs, select the corresponding `New Track`, then `Extract burned-in subtitles` from the drop down. The subtitles will be automatically extracted and OCR'd with Google Lens' OCR using [Chrome Lens Py](https://github.com/bropines/chrome-lens-py).
- If your subtitle files are embedded in your dub video files, select the corresponding `New Track`, then `Embedded in the dub files`. Select the correct track by its language code or track number, as explained above.
- If you want to add a subtitle track from local files, select `Subtitle files in a folder` and drag them in.

By default, DubSync will perform the same operations on the subtitles as the audio, so if your subtitle track was synced to your dub audio, it will stay synced. If you have `Subtitle files in a folder` selected, you can enable the option `Subtitles already synced to reference`, which will not attempt to sync your track. This way you can add an unrelated track in another language, for example.

By default, `Adjust timings using auto-generated subtitles (Whisper)` is also enabled. DubSync will use [Whisper](https://github.com/openai/whisper) to generate a transcript of your dubbed audio after it is synced, and use those are reference to make adjustments to subtitle timings. You may disable if you wish.

#### Manage Tracks
You can adjust the tracks on your output files in the `Manage Tracks` section. Every track on your reference and dub files are added to the output file by default, so you can deselect whichever tracks you don't want.

#### Sync & Mux
You can start the syncing and muxing process in the `Sync & Mux` section. You can set an output folder with the `Open Directory` button or the text box. A lot of files are generated in the process of syncing. These files are automatically cached, so if you want to make a small adjustment, you can rerun the export very quickly. You can also manually clear the cache if needed.

You can view each cut made in each episode in the process of syncing in the `Timeline` section. If you hover over a section, it will display the timestamps. If an episode couldn't sync properly or is missing a large section of audio, it will appear in the `Warnings` section. Logs can also be viewed in `Logs`.


---

## How it works / Advanced Details

1. Pairs of spectral peaks are fingerprinted from both tracks, similar to how Shazam works.
2. Every common frame rate ratio (23.976, 24, 25, 29.97) is tried, both as a resample and as a time stretch, then refined to catch slow drift. PAL releases are sped up 4%, so this happens a lot with older dubs.
3. Each section of the dub gets its own offset, or is marked as not in the episode. This handles different starts, commercial breaks, cut or added scenes, and different openings.
4. Offsets are measured down to the sample with cross-correlation (GCC-PHAT). Any section that is more than 30 ms off is split off and fixed separately.
5. Sections the first pass couldn't place are aligned again on their own.
6. Moments with no dub audio are filled with the reference audio. The dub is also normalized to the reference's loudness.

The dub's subtitles go through the same mapping, and lines from parts of the dub that aren't in the episode are dropped. [Whisper](https://github.com/openai/whisper) then transcribes the synced dub, and the subtitle timings are corrected to match the speech.

### Hardsub Extraction

1. About 100 frames from across the video are used to find the subtitles' location automatically, and whether they are light text with a dark border or the reverse.
2. Every second frame of the subtitle area gets a text mask. Anything that stays lit for most of the episode, like a channel logo, is ignored. A subtitle starts when the mask appears or changes, and ends when it disappears, so timings are accurate to a frame or two.
3. Each subtitle is cropped from several of its frames, the crops are stitched into large images to increase throughput using Google Lens.
4. Duplicate lines are merged, and text that stays on screen, like name cards, is only kept once.

I tested it on 15 Chinese dubbed episodes against a Whisper transcript of the audio. It found 86.9% of the lines with 70.6% precision, VideoSubFinder with the same OCR got 86.3% and 71.8%. Most of the lower precision comes from on-screen text that isn't spoken, like credits and lyrics. A 480p episode takes about 30 to 60 seconds.

### Automatic Checks

Every episode gets a `report.json`, which is shown in the `Check` tab. These are also used for the timeline in the GUI, so you can see exactly where each cut was made.

1. Timing: the synced dub is compared with the original in short windows. An episode passes if nothing is more than 50 ms off.
2. Missing dub audio: anything longer than 20 seconds with no dub audio.
3. Subtitles vs. speech: how many subtitle lines Whisper heard, how much speech has a subtitle, and repeated lines.
4. Dubs disagree: if two dubs of the same episode share little of their speech, one of them is probably the wrong episode.

---

## CLI

Run these commands from the DubSync folder.

### Syncing one episode

For example, if you have a Japanese video, a Mandarin dub and an SRT file that matches the Mandarin audio, you can sync them with:

```sh
python -m dubsync one --ref "Japanese/001.mkv" --dub "Mandarin/001.mkv" --sub "Subtitles/001.srt" --name "Show - 001" --out "Synced"
```

This saves `Show - 001.mkv` and `Show - 001.zh-Hant.srt` in the `Synced` folder. If you only want to sync the audio, leave out `--sub`. You can also use an audio file for `--dub`. If your dub has multiple audio tracks, the CLI uses the first one.

### Syncing a whole series

Use `batch` with the same folders. DubSync pairs the files by episode number, so `Japanese/001.mkv`, `Mandarin/Show - 001.mka` and `Subtitles/001.srt` will all be paired together.

```sh
python -m dubsync batch --ref "Japanese" --dub "Mandarin" --sub "Subtitles" --series "Show" --out "Synced"
```

To sync just the first 3 episodes and episode 5, add `--episodes 1-3,5` to the command.

These options work with both `one` and `batch`:

- `--whisper off` skips the Whisper timing adjustments. The subtitles still follow the cuts made to the audio.
- `--gap silence` fills gaps in the dub with silence. By default, DubSync fills them with the reference audio.
- `--no-mux` skips creating the MKV. You can still save the synced SRT this way.
- `--force` recalculates the audio sync. Use this if you replace an input file and reuse the same output name.

### Extracting burned-in subtitles

If you only want to extract the subtitles, you can give DubSync a single video or a folder of videos. It sends cropped subtitle images to Google Lens for OCR.

```sh
python -m dubsync.hsocr "Mandarin/001.mkv" "Subtitles"
python -m dubsync.hsocr "Mandarin" "Subtitles" --workers 3
```

The first command creates `Subtitles/001.srt`. The second processes up to 3 videos at a time and skips any that already have an SRT in the output folder, so you can stop and resume a batch.

For numbered MKV or MP4 files, you can also specify a range. For example, to extract episodes 5 through 12:

```sh
python tools/hsocr_batch.py "Mandarin" "Subtitles" --first 5 --last 12 --workers 3
```

---

## Contact

Email me at `wyattpetrock@gmail.com`.

---

## Links

<a href="https://www.youtube.com/@furretar6484" target="_blank">
  <img src="https://github.com/gauravghongde/social-icons/blob/master/SVG/Color/Youtube.svg" height="50px" title="YouTube">
</a>

If you'd rather use a locally hosted OCR than Google Lens, consider [RapidVideOCR Desktop](https://github.com/SWHL/RapidVideOCRDesktop) (PaddleOCR).

---
