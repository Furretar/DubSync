[English](README.md) | **日本語**

# DubSync：焼き付け字幕の抽出と吹替の同期

DubSync は Hardsub-Extract-OCR の後継です。できることは2つあります。

1. **焼き付け字幕（ハードサブ）を SRT に抽出**します。VideoSubFinder は使いません。
   字幕の位置を自動で見つけるのでクロップ値の調整は不要で、文字は
   [Chrome Lens Py](https://github.com/bropines/chrome-lens-py) 経由の Google レンズ（Google Cloud Vision）で読み取ります。
2. **吹替を同じ作品の別のリリースに同期**します。吹替の音声と字幕を、たとえば日本語の
   Blu-ray のエンコードの時間軸に合わせ、元の映像・音声と一緒に1つの MKV にまとめます。
   1つのファイルに複数の吹替（例：台湾国語と大陸普通話）を入れられます。

主な用途は、MPVacious での辞書引きと subs2srs のための中国語字幕づくりです。
完成した字幕のアーカイブ：https://github.com/Furretar/Mandarin-Subtitles-Archive
以前の VideoSubFinder を使う方法は [`legacy/`](legacy/) に残してあります。

## インストール（Windows）

1. このリポジトリをダウンロードし、好きな場所に展開します。
2. [Python](https://www.python.org/) 3.11 以降、[ffmpeg](https://ffmpeg.org/)、
   [MKVToolNix](https://mkvtoolnix.download/) をインストールし、`ffmpeg`・`ffprobe`・`mkvmerge`
   に PATH を通します。
3. `01 InstallRequirements.bat` を実行します。

NVIDIA の GPU があると、吹替同期の Whisper の処理が速くなります。GPU がなくても CPU で動きます。

## 焼き付け字幕の抽出

動画を `PutVideosInHere/` に入れて、`PutVideosInHere/ExtractHardsubs.bat` を実行します。
動画ごとに `PutVideosInHere/output/<動画名>.srt` ができます。SRT がすでにある動画は
スキップするので、途中で止めてもやり直せます。

ターミナルから：

```
python tools/hsocr_batch.py 動画フォルダ 出力フォルダ --workers 3
python -m dubsync.hsocr 動画またはフォルダ 出力フォルダ
```

`--workers` は同時に処理する動画の数です（1本あたり CPU のスレッドを約4つ使います）。

### 仕組み

1. **キャリブレーション**：動画全体から約100フレームを取り出し、字幕の位置（多くのフレームで
   文字が出る行の帯）と、縁取り付きの白い文字か、その逆かを判定します。
2. **検出**：字幕の帯だけを ffmpeg でデコードし、1フレームおきに文字のマスク（暗い縁に接する
   明るい線）を作ります。話のほとんどで光っている画素（局のロゴなど）は無視します。マスクが
   現れる・変わるところで字幕が始まり、消えるところで終わるので、時刻の誤差は1〜2フレームです。
   線の太さを使う判定あり・なしの2種類を並行して走らせ、結果を統合します（それぞれが
   もう一方の取りこぼした行を拾うため）。
3. **OCR**：字幕ごとに複数フレームの中央値から切り出し、大きな画像にまとめて Google レンズで
   並列に読み取ります。
4. **後処理**：その話の文字体系（自動判定なので、どの言語でも使えます）を基準にノイズを除き、
   同じ行の重複を1つにまとめ、画面に出続けるテロップ（スコア表示や人物紹介）は毎行ではなく
   1回だけ残します。歌詞などの日本語の行は残します。

吹替作品15話（中国語）で、音声の Whisper 書き起こしを基準に測った結果：再現率 86.9%・精度 70.6%
（VideoSubFinder と同じ OCR の組み合わせでは 86.3%・71.8%）。精度が低めなのは、主に話されない
画面上の文字（クレジットや歌詞）によるものです。480p の1話は30〜60秒ほどで処理できます。

## 吹替の同期（GUI）

`02 RunDubSync.bat` を実行します。

- **Japanese**：映像と音声を残す側のリリースのフォルダ。
- **Dubs**：吹替のフォルダ（複数可）。話数で自動的に対応付け、手動で変更もできます。
- **Subtitles**：吹替ごとに、字幕を SRT ファイル・吹替ファイル内のトラック・焼き付け字幕の
  抽出のどれから取るかを選びます。
- **Sync && Mux**：選んだ話を処理します。**Parallel processing** にチェックを入れると、CPU と
  空きメモリが許す数（1話あたり約3.5GB）だけ同時に処理します。**Accuracy** タブで、話のどの
  部分がどれだけ合っているかを確認できます。
- **Check**：確認が必要な話の一覧（下記）。

ターミナルから：`python -m dubsync one --ref 日本語.mkv --dub 吹替.mkv --sub 吹替.srt --name "作品 - 01"`
または `python -m dubsync batch --ref 日本語フォルダ --dub 吹替フォルダ --sub 字幕フォルダ --out 出力フォルダ`

### 音声の同期の仕組み

吹替は声だけが差し替わり、音楽や効果音は同じなので、そこを照合します。

1. **フィンガープリント**：両方の音声のスペクトルのピークの組（Shazam 方式）。
2. **速度**：よくあるフレームレートの比（23.976 / 24 / 25 / 29.97、1000/1001）を、リサンプル
   （PAL の速度変化）と時間伸縮の両方で試し、さらにわずかなずれも補正します。
3. **区間**：吹替の各部分にオフセットを割り当てるか、リファレンスにない部分として扱います。
   開始位置の違い、CM、カット・追加された場面、オープニングの違いに対応します。
4. **サンプル単位のオフセット**：相互相関（GCC-PHAT）で求め、30ms 以上ずれていると測定された
   部分は区間を分けて補正します。
5. **穴の修復**：最初の処理で位置を決められなかった部分を単独で合わせ直し、音声で確認できた
   ところを埋めます。
6. 吹替の音声がない部分は、吹替の音質と音量に合わせたリファレンスの音声で補完します。吹替の
   音量はリファレンスのラウドネス（ITU-R BS.1770）に合わせます。

### 字幕

吹替の字幕も同じ対応付けで移動します（話に含まれない部分の字幕は除きます）。そのあと同期した
吹替を Whisper で書き起こし、台詞に合わせて字幕の時刻を補正します。

### 自動チェック

話ごとにレポートを作ります。

- **タイミング**：同期した吹替とリファレンスを短い区間ごとに相互相関し、50ms を超えてずれた
  区間がなければ合格です。区間の境目（カット）はさらに細かく確認します。
- **吹替のない部分**：吹替の音声がない部分が20秒を超えるもの。
- **字幕と音声**：音声で聞こえた字幕の行の割合、字幕のある台詞の割合、重複した行。
- **吹替どうしの不一致**：同じ話の2つの吹替で台詞の重なりが少ない場合、片方は別の話（対応付けの
  誤り）の可能性があります。

結果は GUI の **Check** タブに表示され、各話の `report.json` に保存されます。

## SUP から PNG へ
- SUP ファイルのファイル名に特殊文字や中国語の文字を含めないでください。
- 元のツール：https://github.com/mjuhasz/BDSup2Sub

## SUB から SUP へ
- 元のツール：https://www.videohelp.com/software/BDSup2Sub

# リンク
<a href="https://nyaa.si/user/Furretar" target="_blank">
  <img src="https://github.com/user-attachments/assets/bf0a6f97-e1d4-417e-b887-a323cb2f3390" height="50px" title="Nyaa">
</a>
<a href="https://www.youtube.com/@furretar6484" target="_blank">
  <img src="https://github.com/gauravghongde/social-icons/blob/master/SVG/Color/Youtube.svg" height="50px" title="YouTube">
</a>

Discord: furretar

# 補足

Google レンズではなくローカルで動く OCR を使いたい場合は、
[RapidVideOCR Desktop](https://github.com/SWHL/RapidVideOCRDesktop)（PaddleOCR）を検討してください。
