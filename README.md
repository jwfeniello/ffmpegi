<div align="center">

# FFMPEGI

### FFMPEG Intelligent
<sub><i>or ffmpeg idiot in my case</i></sub>

<a href="#readme-top">
  <img alt="typing" src="https://readme-typing-svg.demolab.com/?lines=ffmpegi+convert+this+to+mp4+video.avi;ffmpegi+record+my+screen+for+30+seconds;ffmpegi+crop+to+1080x1080+clip.mp4;ffmpegi+compress+for+discord+big_video.mp4;ffmpegi+rip+the+audio+as+wav+speech.mkv;ffmpegi+compress+to+under+25+mb+video.mp4;ffmpegi+cut+from+1:30+to+2:45+clip.mov;ffmpegi+download+in+1080p+https://youtu.be/abc;ffmpegi+rip+the+audio+as+mp3+https://youtu.be/xyz;ffmpegi+download+and+compress+for+discord+URL;ffmpegi+merge+these+into+mkv+clip1.mp4+clip2.mp4;ffmpegi+speed+it+up+2x+clip.mp4;ffmpegi+make+it+a+gif+clip.mp4;ffmpegi+reverse+it+clip.mp4;ffmpegi+make+this+720p+movie.mkv;ffmpegi+extract+audio+to+mp3+podcast.mp4;ffmpegi+resize+this+to+480p+anime.mp4&font=Fira+Code&size=20&duration=2600&pause=600&color=A855F7&center=true&width=720&height=46&vCenter=true"/>
</a>

</div>

<br/><br/>

A command-line tool that turns natural-language edit, screen recording, and download requests into FFmpeg + yt-dlp commands and instantly runs them. No LLM needed.

```bash
ffmpegi convert this to mp4 video.avi
ffmpegi convert video.avi to mp4
ffmpegi cut from 1:30 to 2:45 and make it 720p clip.mov
ffmpegi speed it up 2x, make it black and white and remove the audio clip.mp4
ffmpegi record my screen for 1 minute and save as demo.mp4
ffmpegi crop to 1920x1080 and compress for discord gameplay.mp4
ffmpegi convert this to h265 using nvidia gpu video.avi
ffmpegi make a gif of the first 3 seconds clip.mp4
ffmpegi burn subtitles subs.srt movie.mkv
ffmpegi compres to undr 25 mb video.mp4
ffmpegi convert to mp4 *.avi
ffmpegi download in 1080p and compress for discord https://youtu.be/xyz
```

Words, files and flags can go in any order. The tool figures out which is which. See everything with `ffmpegi --examples`.

## Requirements

- Windows 10 or later, macOS, or Linux
- [FFmpeg](https://www.gyan.dev/ffmpeg/builds/) on your PATH
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) on your PATH (only needed for URL downloads)
- Python 3.10+ (only if building from source)

## Install

Grab `ffmpegi.exe` from the Releases page and drop it anywhere on your PATH. A folder like `C:\Tools` works fine, add it to your system PATH via Environment Variables.

For URL downloading, install yt-dlp separately:

```bash
pip install yt-dlp
```

Verify:

```bash
ffmpegi --help
```

## What it does

Everything below combines in one request: `cut from 0:30 to 1:00, crop to 1080x1080, slow it down and compress for discord clip.mp4`.

| Task | Example |
|------|---------|
| Trim | `cut from 1:30 to 2:45`, `keep the first 30 seconds`, `start at 2:00 for 45 seconds`, `from 1:00 to the end` |
| Cut out the middle | `remove 1:00 to 1:30`, `cut out 0:10-0:20 and 0:40-0:50` |
| Split | `split into 3 parts`, `split every 30 seconds`, `cut into 10 second clips` |
| Convert | `convert to mp4`, `remux to mkv` (no re-encode), `convert from mkv to webm` |
| Codecs | `convert to h265`, `av1`, `vp9`, `prores`, `crf 20`, `at 5 mbps`, `high quality` |
| GPU encoding | `using nvidia gpu`, `with my amd gpu`, `with quicksync`, `use my gpu` (detects it), falls back to CPU if it can't start |
| Resize | `make it 720p`, `resize to 1280x720`, `make it 1280 wide`, `half the resolution` |
| Crop | `crop to 1920x1080`, `crop to 9:16`, `crop to 640x480 top right`, `crop 100 pixels off the top`, `remove black bars` |
| Letterbox | `add black bars to make it 16:9` |
| Compress | `compress for discord`, `under 25 mb`, `reduce the file size by 50%`, `compress as much as possible` |
| Speed | `speed it up 2x`, `slow it down to half speed`, `slow motion`, `make it a timelapse` |
| Reverse and loop | `reverse it`, `loop it 3 times`, `loop for 1 minute` |
| Rotate and flip | `rotate 90 degrees`, `rotate left`, `turn it upside down`, `flip it horizontally`, `mirror it` |
| Look | `black and white`, `sepia`, `invert the colors`, `brighter`, `darker`, `more contrast`, `more saturated`, `sharpen`, `blur` |
| Clean up | `denoise it`, `stabilize it`, `deinterlace it`, `remove background noise` |
| Fades | `fade in`, `fade out over 2 seconds`, `fade in and out` |
| Frame rate | `set fps to 30`, `60 fps` |
| Audio | `extract the audio as flac`, `remove the audio`, `make it louder`, `lower the volume by 3db`, `normalize the audio`, `remove the silence`, `make it mono`, `320 kbps` |
| Audio tracks | `replace the audio with song.mp3`, `add background music song.mp3`, `delay the audio by 200ms` |
| Subtitles | `burn subtitles subs.srt`, `embed subtitles subs.srt`, `extract the subtitles`, `remove the subtitles` |
| Overlays | `add watermark logo.png top right`, `add text "hello world" at the bottom` |
| GIFs | `make it a gif`, with a proper palette so it doesn't band |
| Stills | `take a screenshot at 1:30`, `save the last frame`, `extract a frame every 10 seconds` |
| Merge | `merge these a.mp4 b.mp4`, even with different sizes, frame rates or a silent clip. `merge with a crossfade`, `merge without re-encoding` |
| Cover art video | `make a video cover.jpg song.mp3` |
| Record | `record my screen for 15 seconds`, `record my screen without audio` |
| Download | `download in 1080p URL`, `rip the audio as mp3 URL` |
| Info | `show info clip.mp4`, `what's the duration clip.mp4` |
| Metadata | `strip the metadata` |

## It understands how people type

Typos get fixed, and it tells you when it did:

```
> ffmpegi comprss for discrod clip.mp4
Did you mean: comprss -> compress, discrod -> discord? Going with that. (--strict turns this off)
```

If a typo could be two things, it asks instead of guessing. Same when a request is ambiguous:

```
> ffmpegi convert to mp5 clip.mp4
I don't know 'mp5'. Did you mean mp3 or mp4?
  1. mp3
  2. mp4
Pick one [1-2, Enter to cancel]:
```

Filenames and flags too:

```
> ffmpegi make it 720p clpi.mp4
File not found: clpi.mp4
Did you mean clip.mp4? [Y/n]

> ffmpegi --dryrun compress clip.mp4
Error: unknown flag --dryrun. Did you mean --dry-run?
```

It also copes with:

- Files anywhere in the sentence: `convert clip.avi to mp4`, `clip.mp4 make it 720p`
- Naming the output in words: `convert clip.avi to out.mp4`, `save as demo.mp4`, `call it final.mp4`
- Filenames with spaces and no quotes: `make it 720p my holiday video.mp4`
- Times however you say them: `1m30s`, `90 secs`, `a minute and a half`, `half an hour`, `the last minute`, `from one minute to two minutes`
- Commas and `&` between instructions: `trim to 30 seconds, make it 720p & mute it`
- Anything it can't place, which it reports instead of silently dropping: `Ignored 'add some sparkles': I didn't understand that part.`

## Progress bars

```
Encoding [#########################...............]  64% 01:03/01:40 15.4x ETA 00:02 5.5 MB
```

Encodes, two-pass encodes, batches, downloads and recordings all get one. Piped into a log file, it prints a plain line every 10% instead. Ctrl+C stops an encode and removes the half-written file, or finishes a recording so it stays playable.

## Size targets actually hit the target

`compress for discord` and `under 25 mb` work out the bitrate from the part you're keeping, encode in two passes, check the result, and go again with less if it came out over. If the budget is too tight for the resolution it scales down first, and it never spends more bits than the source had.

| Preset | Size limit | Max height |
|--------|-----------|------------|
| `discord` | 10 MB | |
| `discord nitro` | 500 MB | |
| `whatsapp` | 16 MB | 720p |
| `email` | 25 MB | 720p |
| `telegram` | 2000 MB | |
| `twitter` | 512 MB | 1080p |
| `instagram` | 1000 MB | 1080p |
| `tiktok` | 287 MB | 1080p |
| `reddit` | 1000 MB | 1080p |
| `mobile` | | 720p |
| `youtube` | | |

Limits change, so check them with `ffmpegi --presets` and pass your own number if a platform has moved on.

## Batches

Several files without "merge" means the same edit on each:

```bash
ffmpegi convert to mp4 *.avi
ffmpegi make it 720p clips/
ffmpegi -o done compress for discord a.mp4 b.mp4 c.mp4
```

## Your files are safe

Auto-named output never overwrites anything: a second run makes `clip_720p_2.mp4`. Naming an existing file with `-o` asks first, or needs `-y` in a script. The output can never be the input.

## Downloading from URLs

Drop a URL anywhere in the command and ffmpegi switches to download mode. Works with anything yt-dlp supports (YouTube, Twitch, Twitter, Vimeo, Reddit, and ~1000 others).

```bash
ffmpegi download in 720p https://youtube.com/watch?v=abc
ffmpegi rip the audio as mp3 https://youtu.be/xyz
ffmpegi grab the best quality https://youtube.com/watch?v=abc
ffmpegi download with english subs https://youtube.com/watch?v=abc
ffmpegi download from 0:30 to 1:00 of https://youtu.be/xyz
```

Combine with edit operations and ffmpegi runs both tools in sequence:

```bash
ffmpegi download in 1080p and compress for discord https://youtu.be/abc
ffmpegi grab the audio as wav and trim from 0:00 to 0:30 https://youtu.be/abc
```

Time ranges on URLs use yt-dlp's section download (faster, smaller, only grabs what you asked for). Several URLs in one command run one after another.

## Flags

| Flag | What it does |
|------|--------------|
| `-o PATH` | Explicit output path, or a folder for batches (otherwise auto-derived) |
| `-n`, `--dry-run` | Print the command(s) without running |
| `-y`, `--yes` | Overwrite a named output without asking |
| `-q`, `--quiet` | No progress bar or status lines |
| `--explain` | Print the parsed plan before running |
| `-v`, `--verbose` | Show commands and full FFmpeg output |
| `--strict` | Don't correct spelling |
| `--examples` | Example requests by category |
| `--presets` | Presets and their limits |
| `--version` | Version |

## Build from source

```bash
git clone https://github.com/jwfeniello/ffmpegi
cd ffmpegi
pip install -r requirements-dev.txt
```

Run from source:

```bash
python src/cli.py convert to mp4 video.avi
```

Build the exe with `build.bat` (or `build.sh` on Linux and macOS). It lands in `dist/`. Copy it onto your PATH.

## Tests

```bash
python -m pytest tests/ -q
```

998 tests. The parser, builder and CLI tests run in seconds. `tests/test_e2e.py` takes a couple of minutes: it runs real requests through real FFmpeg and checks the results with ffprobe, so it needs FFmpeg on your PATH (and skips itself otherwise). Downloads are tested against a local web server, so nothing leaves your machine.

## How it works

1. Spell-check against the tool's own vocabulary, leaving real words, paths and URLs alone
2. Normalize, slang, abbreviations, hedge words, spoken times (1000+ vocabulary entries)
3. Split on sequencers and commas, without splitting inside `from X to Y` or `black and white`
4. Extract operations with a rule table. Each rule removes the words it used, so `2x speed` can't also be read as a resize
5. Read what's left with fuzzy verb matching and the trim, crop, resize and compress extractors, then merge and check for conflicts
6. Probe the input with ffprobe, for lengths, sizes, audio tracks and what the file can actually do
7. Build a deterministic EditPlan into FFmpeg or yt-dlp argv
8. Run it with a progress bar, translate failures into plain English, and verify any size target

The parser is pure rule-based and deterministic. Same input always produces the same output.

## Not supported <sub>yet</sub>

HDR, chroma keying, color grading beyond the look adjustments above, AI upscaling, generating subtitles from speech, removing watermarks or backgrounds, blurring just part of the frame, keeping several separate ranges in one trim, trimming and looping in one go, or entering a ecuadorian bullfighting competition. It will let you know if it can't do something.

# TLDR for regular(ish) people

basically add the exe to your path or put it in your system32 folder (i know it sounds sus) and then you can just type anywhere in cmd prompt with natural language eg

```bash
ffmpegi convert dis video to mkv stupidvideofile.mp4
```

and poof (◡◕⏖◕)ᑐ🝐 ⠁⭒*.✩.*⭒⠁  
that mf is now stupidvideofile.mkv

or to easily record your desktop:

```bash
ffmpegi record dis screen for 5 minutes
```

or for the YouTube ting

```bash
ffmpegi download in 720p and compress for discord https://youtube.com/watch?v=whatever
```
