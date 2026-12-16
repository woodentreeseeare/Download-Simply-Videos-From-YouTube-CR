"""
iPhone / iPad version of download.py, made to run inside the a-Shell app.
Works with YouTube and any other site yt-dlp supports (TikTok, Instagram, Vimeo, X, ...).

Differences from download.py:
  * Saves to ~/Documents/YouTube, which shows up in the Files app under "a-Shell".
  * Prefers H.264 video + AAC audio in an MP4, so files play in Files/Photos.
    (H.264 tops out at 1080p on YouTube; 4K/1440p are VP9/AV1 and are skipped.)
  * Downloads one URL at a time (iOS suspends background apps).
  * URLs can be passed as arguments, which makes it usable from Apple Shortcuts:
        python3 download_ios.py "https://youtu.be/..."
        python3 download_ios.py --audio "https://youtu.be/..."
        python3 download_ios.py --res 720 "https://youtu.be/..."
        python3 download_ios.py --ask "https://youtu.be/..."   (shows the menu)
  * With no URL, it offers the clipboard contents, then asks for input.

Setup in a-Shell:
    pip install -U yt-dlp
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

try:
    from yt_dlp import YoutubeDL
except ImportError:
    print("❌ yt-dlp is not installed. In a-Shell run:  pip install -U yt-dlp")
    sys.exit(1)

VERSION = "2026-12-16b"
MAX_RETRIES = 3
RETRY_DELAY = 2
DEFAULT_OUTPUT = os.path.join(os.path.expanduser("~"), "Documents", "YouTube")
RESOLUTIONS = {"1": None, "2": 1080, "3": 720, "4": 480, "5": 360}

URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
YOUTUBE_HOSTS = ("youtube.com", "youtu.be")
YOUTUBE_PATH_MARKERS = ("/watch?", "/playlist?", "/shorts/", "/live/",
                        "/@", "/channel/", "/c/", "/user/", "youtu.be/")


def parse_urls(text: str) -> List[str]:
    """Pull every link out of free text (shared text often has extra words).

    Any site yt-dlp supports is accepted (TikTok, Instagram, Vimeo, X, ...).
    YouTube links must point at a video, playlist or channel.
    """
    found = []
    for url in URL_PATTERN.findall(text or ""):
        url = url.rstrip(".,;)]}>")
        if any(h in url.lower() for h in YOUTUBE_HOSTS) and not any(m in url for m in YOUTUBE_PATH_MARKERS):
            continue
        if url not in found:
            found.append(url)
    return found


def read_clipboard() -> str:
    """Read the clipboard via a-Shell's pbpaste (or macOS pbpaste). Empty if unavailable."""
    if not shutil.which("pbpaste"):
        return ""
    try:
        return subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return ""


def has_ffmpeg() -> bool:
    """True if ffmpeg can be run. a-Shell's ffmpeg is a built-in command, so
    shutil.which() may miss it; ask yt-dlp's own check as well."""
    if shutil.which("ffmpeg"):
        return True
    try:
        from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
        return bool(FFmpegPostProcessor(None).available)
    except Exception:
        return False


def build_format(audio_only: bool, max_res: Optional[int], ffmpeg: bool) -> str:
    """Format selector that prefers iPhone-playable codecs."""
    if audio_only:
        # Prefer an audio-only stream. If the site only offers combined files,
        # fall back to the smallest video; the audio is extracted afterwards.
        return "bestaudio[ext=m4a]/bestaudio/worst[acodec!=none]/best"

    h = f"[height<={max_res}]" if max_res else ""
    if not ffmpeg:
        # Without ffmpeg, only pre-merged files work (usually 360p).
        return f"best[ext=mp4]{h}/best{h}/best"

    return "/".join([
        f"bestvideo[vcodec^=avc1]{h}+bestaudio[ext=m4a]",   # H.264 + AAC (ideal)
        f"bestvideo[vcodec^=avc1]{h}+bestaudio",
        f"best[ext=mp4]{h}",                                 # pre-merged MP4
        f"bestvideo{h}+bestaudio",                           # last resort (may be VP9/AV1)
        "best",
    ])


def build_options(output_path: str, audio_only: bool, mp3: bool,
                  max_res: Optional[int], ffmpeg: bool, plain_names: bool = False) -> dict:
    # VLC can skip playlist entries whose names contain [ ], so --m3u drops the [id].
    tag = "" if plain_names else " [%(id)s]"
    opts = {
        "format": build_format(audio_only, max_res, ffmpeg),
        "ignoreerrors": True,
        "noplaylist": False,
        "retries": MAX_RETRIES,
        "fragment_retries": MAX_RETRIES,
        "concurrent_fragment_downloads": 1,
        "noprogress": False,
        "progress_with_newline": False,
        # Same as download.py: lets yt-dlp fetch YouTube's challenge solver.
        # Only has an effect if a JavaScript runtime is available.
        "remote_components": ["ejs:github"],
        # Playlist items go in a "<playlist name>/" folder with track numbers;
        # single videos fall back to "." (the main folder).
        "outtmpl": {
            "default": os.path.join(
                output_path, "%(playlist_title|.)s",
                f"%(playlist_index&{{:03d}} - |)s%(title).100B{tag}.%(ext)s"),
        },
        "postprocessors": [],
    }

    if plain_names:
        # Titles like "Song [Official Video]" -> "Song (Official Video)" for VLC.
        from yt_dlp.postprocessor.metadataparser import MetadataParserPP
        rep = MetadataParserPP.Actions.REPLACE
        opts["postprocessors"].append({
            "key": "MetadataParser", "when": "pre_process",
            "actions": [(rep, "title", r"\[", "("), (rep, "title", r"\]", ")")],
        })

    if audio_only:
        if ffmpeg:
            # Always extract: turns a combined video into audio, converts to MP3,
            # and is a fast copy when the stream is already AAC (m4a).
            opts["postprocessors"].append({
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3" if mp3 else "m4a",
                "preferredquality": "192",
            })
        else:
            # Without ffmpeg, only a real audio-only stream can be saved.
            opts["format"] = "bestaudio[ext=m4a]/bestaudio"
            print("⚠️  ffmpeg not found: saving the audio stream as-is (no MP3 conversion).")
    elif ffmpeg:
        opts["merge_output_format"] = "mp4"

    return opts


def describe(info: dict) -> str:
    """Short summary of what was picked, so quality problems are visible."""
    parts = []
    for f in info.get("requested_formats") or [info]:
        if f.get("vcodec") not in (None, "none"):
            parts.append(f"video {f.get('height', '?')}p {f.get('vcodec', '?').split('.')[0]}")
        if f.get("acodec") not in (None, "none"):
            parts.append(f"audio {f.get('acodec', '?').split('.')[0]}")
    return ", ".join(parts)


AUDIO_EXTS = {".m4a", ".mp3", ".aac", ".opus", ".ogg", ".oga", ".flac", ".wav"}


def saved_files(info: Optional[dict]) -> List[str]:
    """Files yt-dlp actually wrote. After a failed download (e.g. HTTP 403)
    yt-dlp still returns the video's details, but with no file path."""
    if not info:
        return []
    return [r["filepath"] for r in info.get("requested_downloads") or []
            if r.get("filepath") and os.path.exists(r["filepath"])]


def saved_ok(info: Optional[dict]) -> bool:
    return bool(saved_files(info))


def not_audio(paths: List[str]) -> List[str]:
    return [p for p in paths if os.path.splitext(p)[1].lower() not in AUDIO_EXTS]


def items_of(info: Optional[dict]) -> List[Tuple[str, str, Optional[float]]]:
    """(file path, title, duration) for each file a download actually saved."""
    if not info:
        return []
    return [(p, info.get("title") or os.path.basename(p), info.get("duration"))
            for p in saved_files(info)]


def write_m3u(items: List[Tuple[str, str, Optional[float]]], out_root: str) -> List[str]:
    """Write one .m3u per folder, listing plain file names (same folder), in
    download order. A YouTube playlist folder gets '<folder name>.m3u'; loose
    files in the main folder get 'Downloads <date time>.m3u'."""
    by_dir: Dict[str, list] = {}
    for item in items:
        by_dir.setdefault(os.path.dirname(os.path.normpath(item[0])), []).append(item)
    written = []
    stamp = time.strftime("%Y-%m-%d %H%M")
    for folder, entries in by_dir.items():
        same_as_root = os.path.abspath(folder) == os.path.abspath(out_root)
        name = f"Downloads {stamp}.m3u" if same_as_root else f"{os.path.basename(folder)}.m3u"
        name = name.replace("[", "(").replace("]", ")")
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("#EXTM3U\n")
            for file_path, title, duration in entries:
                secs = int(duration) if duration else -1
                fh.write(f"#EXTINF:{secs},{title}\n{os.path.basename(file_path)}\n")
        written.append(path)
    return written


def is_youtube(url: str) -> bool:
    return any(h in url.lower() for h in YOUTUBE_HOSTS)


def hls_fallback(opts: dict, audio_only: bool) -> dict:
    """Second try for YouTube: HLS (m3u8) streams, which some YouTube clients
    serve without the JavaScript challenge that a-Shell cannot solve."""
    alt = dict(opts)
    alt["format"] = ("bestaudio[protocol^=m3u8]/worst[protocol^=m3u8]" if audio_only
                     else "best[protocol^=m3u8][vcodec^=avc1]/best[protocol^=m3u8]")
    return alt


def run_once(url: str, opts: dict, audio_only: bool = False) -> dict:
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
    if info is None:
        return {"url": url, "ok": False, "count": 0,
                "msg": "Could not read video info (private, removed, or blocked)."}
    if info.get("_type") == "playlist":
        entries = list(info.get("entries") or [])
        n = sum(1 for e in entries if saved_ok(e))
        skipped = len(entries) - n
        wrong = [p for e in entries for p in not_audio(saved_files(e))] if audio_only else []
        msg = f"Playlist/channel '{info.get('title', '?')}': {n} of {len(entries)} item(s) downloaded"
        if skipped:
            msg += (f"\n   ⚠️  {skipped} item(s) not saved (see ERROR lines above; "
                    "e.g. HTTP 403, private, region-locked, or not free to stream)")
        if wrong:
            msg += (f"\n   ⚠️  {len(wrong)} item(s) saved as VIDEO: audio extraction failed "
                    "(see ERROR/ffmpeg lines above)")
        items = [it for e in entries for it in items_of(e)]
        return {"url": url, "ok": n > 0, "count": n, "skipped": skipped, "msg": msg, "items": items}
    if not saved_ok(info):
        return {"url": url, "ok": False, "count": 0,
                "msg": f"'{info.get('title', '?')}' was found but NOT saved (see ERROR above)."}
    files = saved_files(info)
    names = ", ".join(os.path.basename(p) for p in files)
    msg = f"'{info.get('title', '?')}' (source: {describe(info)})\n   💾 Saved: {names}"
    if audio_only and not_audio(files):
        msg += ("\n   ⚠️  Saved as VIDEO: converting to audio failed "
                "(see ERROR/ffmpeg lines above; please share them)")
    return {"url": url, "ok": True, "count": 1, "msg": msg, "items": items_of(info)}


def download_one(url: str, opts: dict, audio_only: bool = False) -> dict:
    last_error = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            result = run_once(url, opts, audio_only)
            if not result["ok"] and is_youtube(url) and not result.get("count"):
                print("🔁 Retrying with YouTube's HLS streams...")
                try:
                    retry = run_once(url, hls_fallback(opts, audio_only), audio_only)
                    if retry["ok"] or retry.get("count"):
                        return retry
                except Exception:
                    pass  # no HLS streams offered; report the original failure
                result["msg"] += ("\n   💡 YouTube blocked this download (likely needs a JavaScript "
                                  "runtime, which a-Shell lacks). Try again later or update yt-dlp.")
            return result
        except Exception as error:  # network hiccups are common on mobile
            last_error = error
            if attempt < MAX_RETRIES:
                wait = RETRY_DELAY * (2 ** (attempt - 1))
                print(f"⚠️  Attempt {attempt}/{MAX_RETRIES} failed: {str(error)[:120]}. Retrying in {wait}s...")
                time.sleep(wait)
    return {"url": url, "ok": False, "count": 0, "msg": f"Failed: {last_error}"}


def ask(prompt: str, default: str = "") -> str:
    try:
        answer = input(prompt).strip()
    except EOFError:
        return default
    return answer or default


def interactive_urls() -> List[str]:
    clip = parse_urls(read_clipboard())
    if clip:
        print("📋 Found in clipboard:")
        for u in clip:
            print(f"   • {u}")
        if ask("Use these? [Y/n]: ", "y").lower().startswith("y"):
            return clip
    text = ask("Paste video link(s): ")
    return parse_urls(text)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Video downloader (YouTube + other yt-dlp sites) for a-Shell on iOS")
    parser.add_argument("urls", nargs="*", help="video/playlist/channel URLs from YouTube or other supported sites")
    parser.add_argument("--audio", action="store_true", help="audio only (M4A)")
    parser.add_argument("--mp3", action="store_true", help="audio only, converted to MP3")
    parser.add_argument("--res", type=int, choices=[1080, 720, 480, 360], help="max video height")
    parser.add_argument("--out", default=DEFAULT_OUTPUT, help=f"output folder (default: {DEFAULT_OUTPUT})")
    parser.add_argument("--list-formats", action="store_true", help="show available formats and exit")
    parser.add_argument("--m3u", action="store_true",
                        help="also write an .m3u playlist (for VLC) next to the files")
    parser.add_argument("--ask", action="store_true",
                        help="ask video/audio + quality even when URLs are given (for Shortcuts)")
    args = parser.parse_args(argv)

    print(f"📥 download_ios.py version {VERSION}  ({os.path.abspath(__file__)})")
    interactive = not args.urls or args.ask
    urls = parse_urls(" ".join(args.urls)) if args.urls else interactive_urls()
    if not urls and args.urls and args.ask:
        urls = interactive_urls()  # shared text had no link: fall back to clipboard/prompt
    if not urls:
        print("❌ No valid video links found.")
        return 1

    if args.list_formats:
        with YoutubeDL({"listformats": True}) as ydl:
            ydl.extract_info(urls[0], download=False)
        return 0

    audio_only = args.audio or args.mp3
    max_res = args.res
    if interactive and not audio_only:
        choice = ask("\n1. Video (MP4)  2. Audio (M4A)  3. Audio (MP3)\nChoose [1]: ", "1")
        if choice in ("2", "3"):
            audio_only, args.mp3 = True, choice == "3"
        else:
            max_res = RESOLUTIONS.get(ask(
                "Max quality: 1. Best (≤1080p H.264)  2. 1080p  3. 720p  4. 480p  5. 360p\nChoose [1]: ",
                "1"))

    if interactive and not args.m3u:
        args.m3u = ask("Also make a VLC playlist (.m3u)? [y/N]: ", "n").lower().startswith("y")

    ffmpeg = has_ffmpeg()
    mode = ("Audio (MP3)" if args.mp3 else "Audio (M4A)") if audio_only else \
        (f"Video (max {max_res}p)" if max_res else "Video (best)")
    print(f"\n🎛️  Mode: {mode}   ffmpeg: {'found' if ffmpeg else 'NOT found'}")
    if not ffmpeg and not audio_only:
        print("⚠️  ffmpeg not found: only pre-merged files can be saved (usually 360p).")

    os.makedirs(args.out, exist_ok=True)
    opts = build_options(args.out, audio_only, args.mp3, max_res, ffmpeg, plain_names=args.m3u)

    print(f"\n📁 Saving to: {args.out}")
    print(f"🎬 {len(urls)} URL(s), one at a time\n" + "-" * 40)

    results = []
    for i, url in enumerate(urls, 1):
        print(f"\n[{i}/{len(urls)}] {url}")
        result = download_one(url, opts, audio_only)
        print(("✅ " if result["ok"] else "❌ ") + result["msg"])
        results.append(result)

    ok = sum(r["count"] for r in results if r["ok"])
    failed = [r for r in results if not r["ok"]]
    print("\n" + "=" * 40)
    skipped = sum(r.get("skipped", 0) for r in results)
    print(f"✅ Downloaded: {ok}   ⚠️  Skipped items: {skipped}   ❌ Failed URLs: {len(failed)}")
    for r in failed:
        print(f"   • {r['url']}\n     {r['msg']}")
    if args.m3u:
        all_items = [it for r in results if r["ok"] for it in r.get("items", [])]
        for path in write_m3u(all_items, args.out):
            print(f"🎶 Playlist: {os.path.relpath(path, args.out)}")
        if all_items:
            print("   Move the .m3u together with its files into VLC (same folder).")
    if ok:
        print("📂 Open the Files app → On My iPhone → a-Shell → YouTube")
    return 0 if not failed else 2


if __name__ == "__main__":
    sys.exit(main())
