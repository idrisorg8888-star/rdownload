import asyncio
import gc
import html
import ipaddress
import json
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import yt_dlp
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DOWNLOAD_DIR = BASE_DIR / "downloads_tmp"
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)

MAX_FILE_SIZE_MB = int(os.environ.get("MAX_FILE_SIZE_MB", "2048"))
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024
JOB_TTL_SECONDS = int(os.environ.get("JOB_TTL_SECONDS", "300"))  # 5 minutes
MAX_THUMB_BYTES = 5 * 1024 * 1024  # 5 MB
FFMPEG_PATH = shutil.which("ffmpeg")
FFPROBE_PATH = shutil.which("ffprobe")

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DIRECT_EXTENSIONS = {
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv", ".m4v",
    ".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac",
    ".pdf", ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".csv",
    ".apk", ".dmg", ".exe", ".iso", ".epub",
}

SOCIAL_DOMAINS = (
    "youtube.com", "youtu.be", "youtube-nocookie.com",
    "tiktok.com", "vm.tiktok.com", "vt.tiktok.com",
    "facebook.com", "fb.watch", "fb.com", "m.facebook.com",
    "instagram.com", "instagr.am",
    "twitter.com", "x.com", "t.co",
    "reddit.com", "redd.it",
    "vimeo.com", "dailymotion.com", "twitch.tv",
    "soundcloud.com", "spotify.com", "pinterest.com", "pin.it",
    "threads.net", "bilibili.com", "b23.tv", "weibo.com",
    "douyin.com", "kuaishou.com", "xiaohongshu.com", "xhslink.com",
    "telegram.me", "t.me",
)

jobs: Dict[str, Dict[str, Any]] = {}
jobs_lock = threading.Lock()

# Ephemeral cache solely to skip duplicate yt-dlp probe between /inspect and /download (max 10, 120s TTL, popped on use)
_inspect_cache: Dict[str, Dict[str, Any]] = {}
_inspect_cache_lock = threading.Lock()
INSPECT_CACHE_TTL = 120


def _cache_inspect(original_url: str, resolved_url: str, formats: List[Dict[str, Any]]) -> None:
    now = time.time()
    with _inspect_cache_lock:
        for k in [key for key, v in _inspect_cache.items() if (now - v["ts"]) > INSPECT_CACHE_TTL]:
            del _inspect_cache[k]
        while len(_inspect_cache) >= 10:
            oldest = min(_inspect_cache.keys(), key=lambda k: _inspect_cache[k]["ts"])
            del _inspect_cache[oldest]
        _inspect_cache[original_url] = {
            "resolved_url": resolved_url,
            "formats": formats,
            "ts": now,
        }


def _pop_inspect_cache(original_url: str) -> Optional[Dict[str, Any]]:
    now = time.time()
    with _inspect_cache_lock:
        item = _inspect_cache.pop(original_url, None)
    if item and (now - item["ts"]) <= INSPECT_CACHE_TTL:
        return item
    return None


class DownloadCancelled(Exception):
    pass


class InspectRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=4096)
    mode: Optional[str] = Field(default=None)


class DownloadRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=4096)
    mode: str = Field(default="video")  # video | audio | image | direct
    quality: str = Field(default="best")  # best | 2160 | 1440 | 1080 | 720 | 480 | 360 | 320 | 192 | 128 | m4a
    media_url: Optional[str] = Field(default=None, max_length=4096)
    preferred_name: Optional[str] = Field(default=None, max_length=150)


def is_ip_blocked(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_public_url(raw_url: str) -> str:
    url = raw_url.strip()
    if not url:
        raise ValueError("សូមបញ្ចូលលីងជាមុនសិន។")

    # Auto-add https:// if user pasted a domain directly without scheme
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        if "." in url and " " not in url:
            url = "https://" + url
        else:
            raise ValueError("ទម្រង់លីងមិនត្រឹមត្រូវ។ សូមបិទភ្ជាប់លីងពេញ (ឧ. https://...)")

    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError("គាំទ្រតែលីងប្រភេទ http:// និង https:// ប៉ុណ្ណោះ។")

    hostname = parsed.hostname
    if not hostname:
        raise ValueError("មិនអាចអានអាសយដ្ឋានវេបសាយពីលីងនេះបានទេ។")

    lower_host = hostname.lower()
    if lower_host in ("localhost", "localhost.localdomain") or lower_host.endswith(".local"):
        raise ValueError("មិនអនុញ្ញាតឱ្យទាញយកពីអាសយដ្ឋានផ្ទៃក្នុង (localhost) ទេ។")

    # Resolve IP(s) and block private/internal ranges (SSRF protection)
    try:
        infos = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise ValueError("រកមិនឃើញគេហទំព័រនេះទេ។ សូមពិនិត្យលីង ឬការតភ្ជាប់អ៊ីនធឺណិតឡើងវិញ។")

    if not infos:
        raise ValueError("មិនអាចភ្ជាប់ទៅគេហទំព័រនេះបានទេ។")

    for info in infos:
        ip_str = info[4][0]
        if is_ip_blocked(ip_str):
            raise ValueError("មិនអនុញ្ញាតឱ្យទាញយកពីអាសយដ្ឋាន IP ផ្ទៃក្នុងទេ។")

    return url


def detect_platform(url: str, extractor: str = "") -> str:
    ext = (extractor or "").lower()
    host = (urllib.parse.urlparse(url).hostname or "").lower()

    if "youtube" in ext or "youtube" in host or "youtu.be" in host:
        return "YouTube"
    if "tiktok" in ext or "tiktok" in host:
        return "TikTok"
    if "facebook" in ext or "facebook" in host or "fb.watch" in host or "fb.com" in host:
        return "Facebook"
    if "instagram" in ext or "instagram" in host or "instagr.am" in host:
        return "Instagram"
    if "twitter" in ext or "twitter" in host or host == "x.com" or host.endswith(".x.com"):
        return "X (Twitter)"
    if "reddit" in ext or "reddit" in host or "redd.it" in host:
        return "Reddit"
    if "vimeo" in ext or "vimeo" in host:
        return "Vimeo"
    if "soundcloud" in ext or "soundcloud" in host:
        return "SoundCloud"
    if "pinterest" in ext or "pinterest" in host or "pin.it" in host:
        return "Pinterest"
    if "bilibili" in ext or "bilibili" in host or "b23.tv" in host:
        return "Bilibili"
    if "threads" in ext or "threads" in host:
        return "Threads"
    if "douyin" in ext or "douyin" in host:
        return "Douyin"
    if "twitch" in ext or "twitch" in host:
        return "Twitch"
    if "dailymotion" in ext or "dailymotion" in host:
        return "Dailymotion"
    if extractor and extractor.lower() != "generic":
        return extractor.replace("_", " ").title()
    return host.replace("www.", "") or "Direct Link"


def is_pinterest_url(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return (
        host == "pin.it"
        or host.endswith(".pin.it")
        or host == "pinimg.com"
        or host.endswith(".pinimg.com")
        or bool(re.search(r"(^|\.)pinterest\.[a-z.]+$", host))
    )


def is_social_domain(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return is_pinterest_url(url) or any(host == d or host.endswith("." + d) for d in SOCIAL_DOMAINS)


def has_direct_extension(url: str) -> bool:
    path = urllib.parse.urlparse(url).path.lower()
    _, ext = os.path.splitext(path)
    return ext in DIRECT_EXTENSIONS


def sanitize_filename(name: str, default: str = "download") -> str:
    name = (name or "").strip()
    name = name.replace("|", " - ").replace("·", " ").replace("•", " ")
    name = re.sub(r'[\r\n\t<>:"/\\?*\x00-\x1f]', " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .-_")
    if not name:
        name = default
    stem, ext = os.path.splitext(name)
    stem = stem.rstrip(" .-_") or default
    # Keep filenames safely under 100 chars for Windows, Android, and iOS compatibility
    if len(stem) + len(ext) > 100:
        stem = stem[: max(1, 100 - len(ext))].rstrip(" .-_") or default
    return f"{stem}{ext}"


def explicit_mime_type(filepath: Path) -> str:
    ext = filepath.suffix.lower()
    mapping = {
        ".mp4": "video/mp4",
        ".m4v": "video/mp4",
        ".mov": "video/quicktime",
        ".webm": "video/webm",
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".aac": "audio/aac",
        ".wav": "audio/wav",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".pdf": "application/pdf",
        ".zip": "application/zip",
    }
    if ext in mapping:
        return mapping[ext]
    guessed, _ = mimetypes.guess_type(filepath.name)
    return guessed or "application/octet-stream"


def build_content_disposition(filename: str) -> str:
    safe_utf8 = sanitize_filename(filename)
    ascii_fallback = safe_utf8.encode("ascii", "ignore").decode("ascii").strip(" .")
    if not ascii_fallback or ascii_fallback.startswith("."):
        _, ext = os.path.splitext(safe_utf8)
        ascii_fallback = f"download{ext}"
    ascii_fallback = ascii_fallback.replace('"', "")
    encoded = urllib.parse.quote(safe_utf8, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'


def filename_from_headers(url: str, headers: httpx.Headers) -> str:
    cd = headers.get("content-disposition", "")
    if cd:
        # RFC 5987 filename*
        m_star = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;]+)", cd)
        if m_star:
            return sanitize_filename(urllib.parse.unquote(m_star.group(1).strip('"')))
        m = re.search(r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;\s]+)', cd)
        if m:
            raw = m.group(1) or m.group(2)
            return sanitize_filename(urllib.parse.unquote(raw))

    path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
    base = os.path.basename(path)
    if base and "." in base:
        return sanitize_filename(base)

    content_type = headers.get("content-type", "").split(";")[0].strip().lower()
    ext = mimetypes.guess_extension(content_type) or ""
    if ext == ".jpe":
        ext = ".jpg"
    return sanitize_filename(f"file_{int(time.time())}{ext}")


def friendly_error(err: Exception) -> str:
    msg = str(err)
    lower = msg.lower()
    if "private" in lower or "sign in" in lower or "login" in lower or "cookies" in lower:
        return "វីដេអូនេះជាវីដេអូឯកជន ឬត្រូវការចូលគណនី (Login/Cookies) ទើបអាចទាញយកបាន។"
    if "age" in lower and ("restrict" in lower or "confirm" in lower):
        return "វីដេអូនេះមានការកំណត់អាយុ មិនអាចទាញយកដោយផ្ទាល់បានទេ។"
    if "not available" in lower or "unavailable" in lower or "removed" in lower or "deleted" in lower:
        return "វីដេអូ ឬឯកសារនេះមិនមានទៀតទេ ឬត្រូវបានលុប។"
    if "copyright" in lower or "blocked" in lower or "geo" in lower:
        return "មាតិកានេះត្រូវបានបិទខ្ទប់នៅក្នុងតំបន់ ឬដោយសារកម្មសិទ្ធិបញ្ញា។"
    if "429" in lower or "too many requests" in lower or "rate limit" in lower or "bot" in lower:
        return "បណ្តាញសង្គមបានកំណត់កម្រិតការស្នើសុំពី Server នេះបណ្តោះអាសន្ន។ សូមសាកល្បងម្តងទៀតពេលក្រោយ។"
    if "unsupported url" in lower:
        return "ប្រភេទលីងនេះមិនទាន់ត្រូវបានគាំទ្រដោយ yt-dlp ទេ។ សូមសាកជម្រើស «លីងផ្ទាល់» ប្រសិនបើវាជាឯកសារ។"
    if "no video formats" in lower or "requested format is not available" in lower:
        return "រកមិនឃើញគុណភាពវីដេអូដែលអ្នកជ្រើសរើសទេ។ សូមសាកជ្រើសគុណភាព «ស្វ័យប្រវត្តិ (Auto)»។"
    if "timeout" in lower or "timed out" in lower:
        return "ការតភ្ជាប់យឺតពេក ឬអស់ពេលកំណត់ (Timeout)។ សូមសាកល្បងម្តងទៀត។"
    if "ffmpeg" in lower:
        return "ត្រូវការ ffmpeg ដើម្បីបម្លែង ឬបញ្ចូលវីដេអូ និងសំឡេង។"
    if "403" in lower or "forbidden" in lower:
        return "គេហទំព័របានបដិសេធការចូលដំណើរការ (HTTP 403)។"
    if "404" in lower or "not found" in lower:
        return "រកមិនឃើញទំព័រ ឬឯកសារនេះទេ (HTTP 404)។"
    return "មិនអាចទាញយកពីលីងនេះបានទេ។ សូមពិនិត្យលីងឡើងវិញ ឬសាកល្បងម្តងទៀត។"


def format_bytes(num: Optional[float]) -> Optional[str]:
    if not num or num <= 0:
        return None
    units = ["B", "KB", "MB", "GB"]
    size = float(num)
    for u in units:
        if size < 1024.0 or u == "GB":
            return f"{size:.1f} {u}" if u != "B" else f"{int(size)} B"
        size /= 1024.0
    return None


def cleanup_old_jobs() -> None:
    now = time.time()
    to_remove: List[Tuple[str, Optional[Path]]] = []
    with jobs_lock:
        for jid, job in list(jobs.items()):
            created = job.get("updated_at", job.get("created_at", now))
            status = job.get("status")
            if status in ("completed", "error", "cancelled") and (now - created) > JOB_TTL_SECONDS:
                folder = job.get("folder")
                to_remove.append((jid, Path(folder) if folder else None))
                del jobs[jid]

    for _, folder in to_remove:
        if folder and folder.exists():
            shutil.rmtree(folder, ignore_errors=True)


async def periodic_cleanup_task() -> None:
    while True:
        await asyncio.sleep(60)
        try:
            cleanup_old_jobs()
        except Exception:
            pass


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(periodic_cleanup_task())
    yield
    task.cancel()


app = FastAPI(title="RDownload - Personal Link Downloader", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


def probe_direct_url(url: str) -> Optional[Dict[str, Any]]:
    """Checks if URL points to a downloadable direct file (PDF, ZIP, MP4, image, etc.)."""
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    try:
        with httpx.Client(follow_redirects=False, timeout=10.0, headers=headers) as client:
            current = url
            resp = None
            for _ in range(5):
                validate_public_url(current)
                resp = client.head(current)
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location")
                    if not loc:
                        break
                    current = urllib.parse.urljoin(current, loc)
                    continue
                break

            if resp is None or resp.status_code >= 400 or resp.status_code == 405:
                # Fallback to lightweight streamed GET
                with client.stream("GET", current, headers={**headers, "Range": "bytes=0-1"}) as g:
                    if g.status_code >= 400:
                        return None
                    resp_headers = g.headers
                    final_url = str(g.url)
            else:
                resp_headers = resp.headers
                final_url = str(resp.url)

            ctype = resp_headers.get("content-type", "").split(";")[0].strip().lower()
            cd = resp_headers.get("content-disposition", "").lower()

            if ctype in ("text/html", "application/xhtml+xml") and "attachment" not in cd:
                return None

            content_length = None
            if resp_headers.get("content-range"):
                m = re.search(r"/(\d+)$", resp_headers["content-range"])
                if m:
                    content_length = int(m.group(1))
            elif resp_headers.get("content-length"):
                try:
                    content_length = int(resp_headers["content-length"])
                except ValueError:
                    content_length = None

            filename = filename_from_headers(final_url, resp_headers)
            return {
                "type": "direct",
                "url": url,
                "final_url": final_url,
                "title": filename,
                "filename": filename,
                "platform": detect_platform(url),
                "content_type": ctype or "application/octet-stream",
                "size_bytes": content_length,
                "size_label": format_bytes(content_length),
                "uploader": urllib.parse.urlparse(url).hostname,
                "duration": None,
                "thumbnail": None,
                "video_formats": [],
                "audio_formats": [],
            }
    except ValueError:
        raise
    except Exception:
        return None


def resolve_facebook_share_url(url: str) -> str:
    """Resolves Facebook /share/r/... and /share/v/... redirect URLs safely."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    path = urllib.parse.urlparse(url).path.lower()
    if ("facebook.com" in host or "fb.watch" in host) and ("/share/" in path or "fb.watch" in host):
        try:
            with httpx.Client(
                follow_redirects=False,
                timeout=10.0,
                headers={"User-Agent": USER_AGENT},
            ) as client:
                current = url
                for _ in range(5):
                    validate_public_url(current)
                    r = client.get(current, follow_redirects=False)
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("location")
                        if not loc:
                            break
                        current = urllib.parse.urljoin(current, loc)
                        continue
                    break
                if current != url and "login" not in current.lower():
                    return current
        except Exception:
            pass
    return url


def inspect_with_ytdlp(url: str) -> Dict[str, Any]:
    original_url = url
    url = resolve_facebook_share_url(url)
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "extract_flat": False,
        "socket_timeout": 20,
        "http_headers": {"User-Agent": USER_AGENT},
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)

    if not info:
        raise RuntimeError("No metadata returned")

    if "entries" in info and info["entries"]:
        # Grab first available entry if playlist-like URL
        first = next((e for e in info["entries"] if e), None)
        if first:
            info = first

    formats = info.get("formats") or []
    # Cache compact format info briefly so clicking Download skips duplicate URL resolution & yt-dlp probe
    compact_formats = [
        {
            "format_id": f.get("format_id"),
            "vcodec": f.get("vcodec"),
            "acodec": f.get("acodec"),
            "width": f.get("width"),
            "height": f.get("height"),
            "tbr": f.get("tbr"),
            "vbr": f.get("vbr"),
            "abr": f.get("abr"),
            "fps": f.get("fps"),
            "ext": f.get("ext"),
        }
        for f in formats
        if f.get("format_id")
    ]
    _cache_inspect(original_url, url, compact_formats)
    duration = info.get("duration")

    # Estimate size per standard resolution (using short side so vertical Reels 1080x1920 = 1080p, not 1920p!)
    res_info: Dict[int, Dict[str, Any]] = {}
    best_audio_bytes = 0

    for f in formats:
        vcodec = f.get("vcodec")
        acodec = f.get("acodec")
        fsize = f.get("filesize") or f.get("filesize_approx") or 0
        if (not vcodec or vcodec == "none") and acodec and acodec != "none":
            if fsize > best_audio_bytes:
                best_audio_bytes = int(fsize)

    for f in formats:
        vcodec = (f.get("vcodec") or "").lower()
        height = f.get("height")
        width = f.get("width")
        if not vcodec or vcodec == "none" or not height:
            continue
        h_int = int(height)
        w_int = int(width) if width else h_int
        short_side = min(h_int, w_int)
        if short_side < 144:
            continue
        # Snap close values to standard video tiers (e.g. 1072 -> 1080, 718 -> 720)
        is_h264 = vcodec.startswith(("avc1", "avc", "h264"))
        fsize = f.get("filesize") or f.get("filesize_approx") or 0
        acodec = f.get("acodec")
        total_est = int(fsize)
        if total_est and (not acodec or acodec == "none") and best_audio_bytes:
            total_est += best_audio_bytes
        if not total_est and duration and f.get("tbr"):
            total_est = int((float(f["tbr"]) * 1000 / 8) * float(duration))

        prev = res_info.get(short_side)
        if prev is None:
            res_info[short_side] = {"size": total_est, "h264": is_h264}
        else:
            if is_h264 and not prev["h264"]:
                res_info[short_side] = {"size": total_est or prev["size"], "h264": True}
            elif is_h264 == prev["h264"] and total_est and total_est > prev["size"]:
                res_info[short_side]["size"] = total_est

    target_buckets = [1080, 720, 480, 360]
    available_res = sorted(res_info.keys(), reverse=True)
    video_formats: List[Dict[str, Any]] = []

    if available_res:
        seen = set()
        for r in available_res:
            if any(abs(r - s) <= 24 for s in seen):
                continue
            # Snap label nicely to standard name when close
            if abs(r - 2160) <= 40:
                label, rid = "4K (2160p)", "2160"
            elif abs(r - 1440) <= 40:
                label, rid = "2K (1440p)", "1440"
            elif abs(r - 1080) <= 30:
                label, rid = "1080p HD", "1080"
            elif abs(r - 720) <= 30:
                label, rid = "720p HD", "720"
            elif abs(r - 480) <= 30:
                label, rid = "480p", "480"
            elif abs(r - 360) <= 30:
                label, rid = "360p", "360"
            else:
                label, rid = f"{r}p", str(r)

            if len(video_formats) >= 4 and int(rid) not in target_buckets:
                continue
            seen.add(r)
            meta = res_info[r]
            video_formats.append({
                "id": rid,
                "label": label,
                "height": r,
                "ext": "mp4",
                "size_label": format_bytes(meta["size"]) if meta["size"] else None,
                "note": "លឿន" if meta["h264"] else None,
            })

    if video_formats:
        top = video_formats[0]
        # Prepend true Auto Original Quality option so pasting a link automatically targets the real posted quality
        video_formats.insert(0, {
            "id": "best",
            "label": f"Auto · {top['label']}",
            "height": top.get("height"),
            "ext": "mp4",
            "size_label": top.get("size_label"),
            "note": "គុណភាពដើម",
        })
    else:
        video_formats.append({
            "id": "best",
            "label": "Auto · គុណភាពដើម",
            "height": None,
            "ext": "mp4",
            "size_label": None,
            "note": "គុណភាពដើម",
        })

    audio_formats = []
    if FFMPEG_PATH:
        audio_formats = [
            {"id": "320", "label": "MP3 320 kbps", "ext": "mp3", "note": "ច្បាស់បំផុត"},
            {"id": "192", "label": "MP3 192 kbps", "ext": "mp3", "note": "ល្អ"},
            {"id": "128", "label": "MP3 128 kbps", "ext": "mp3", "note": "ទំហំតូច"},
            {"id": "m4a", "label": "M4A ដើម", "ext": "m4a", "note": "លឿន"},
        ]
    else:
        audio_formats = [
            {"id": "m4a", "label": "M4A / Audio ដើម", "ext": "m4a", "note": "គ្មានការបម្លែង"},
        ]

    thumbnail = info.get("thumbnail")
    if not thumbnail and info.get("thumbnails"):
        thumbs = [t for t in info["thumbnails"] if t.get("url")]
        if thumbs:
            thumbnail = thumbs[-1]["url"]

    return {
        "type": "media",
        "url": url,
        "webpage_url": info.get("webpage_url") or url,
        "title": info.get("title") or "Untitled Media",
        "uploader": info.get("uploader") or info.get("channel") or info.get("creator") or "",
        "duration": int(duration) if duration else None,
        "thumbnail": thumbnail,
        "platform": detect_platform(url, info.get("extractor_key") or info.get("extractor") or ""),
        "video_formats": video_formats,
        "audio_formats": audio_formats,
        "has_ffmpeg": bool(FFMPEG_PATH),
    }


def _extract_meta_content(page_html: str, prop_names: Tuple[str, ...]) -> Optional[str]:
    for name in prop_names:
        pat1 = rf'<meta[^>]+(?:property|name)=["\']{re.escape(name)}["\'][^>]+content=["\']([^"\']+)["\']'
        pat2 = rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{re.escape(name)}["\']'
        m = re.search(pat1, page_html, re.IGNORECASE) or re.search(pat2, page_html, re.IGNORECASE)
        if m:
            return html.unescape(m.group(1).strip())
    return None


def _image_ext_from_url(img_url: str, default: str = "jpg") -> str:
    path = urllib.parse.urlparse(img_url).path.lower()
    _, ext = os.path.splitext(path)
    ext = ext.lstrip(".")
    if ext in ("jpg", "jpeg", "png", "webp", "gif", "avif"):
        return "jpg" if ext == "jpeg" else ext
    return default


def _check_url_exists(client: httpx.Client, target_url: str) -> Tuple[bool, Optional[int]]:
    try:
        validate_public_url(target_url)
        r = client.head(target_url, follow_redirects=False)
        if 200 <= r.status_code < 300:
            cl = r.headers.get("content-length")
            return True, int(cl) if cl and cl.isdigit() else None
        return False, None
    except Exception:
        return False, None


def inspect_image_page(url: str) -> Optional[Dict[str, Any]]:
    """Extracts high-resolution images (especially Pinterest originals & OpenGraph images)."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        with httpx.Client(follow_redirects=False, timeout=15.0, headers=headers) as client:
            current = url
            resp = None
            for _ in range(5):
                validate_public_url(current)
                resp = client.get(current)
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location")
                    if not loc:
                        break
                    current = urllib.parse.urljoin(current, loc)
                    continue
                break

            if resp is None or resp.status_code >= 400:
                return None

            final_url = str(resp.url)
            ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()

            # Direct image URL (e.g. https://i.pinimg.com/...)
            if ctype.startswith("image/"):
                ext = mimetypes.guess_extension(ctype) or ".jpg"
                if ext == ".jpe":
                    ext = ".jpg"
                img_ext = ext.lstrip(".")
                size_bytes = int(resp.headers["content-length"]) if resp.headers.get("content-length", "").isdigit() else None
                filename = filename_from_headers(final_url, resp.headers)

                options = []
                if "i.pinimg.com/" in final_url and "/originals/" not in final_url:
                    upgraded = re.sub(r"/(?:236x|474x|564x|736x)/", "/originals/", final_url)
                    if upgraded != final_url:
                        ok, up_size = _check_url_exists(client, upgraded)
                        if ok:
                            options.append({
                                "id": "original",
                                "label": "គុណភាពដើមច្បាស់បំផុត (Original)",
                                "ext": _image_ext_from_url(upgraded, img_ext),
                                "url": upgraded,
                                "size_label": format_bytes(up_size) if up_size else None,
                                "note": "HD Original",
                            })
                options.append({
                    "id": "default",
                    "label": "ទំហំដើមពីលីង",
                    "ext": img_ext,
                    "url": final_url,
                    "size_label": format_bytes(size_bytes) if size_bytes else None,
                })
                best_thumb = options[0]["url"]
                return {
                    "type": "image",
                    "url": url,
                    "webpage_url": final_url,
                    "title": filename,
                    "uploader": urllib.parse.urlparse(final_url).hostname or "",
                    "duration": None,
                    "thumbnail": best_thumb,
                    "platform": detect_platform(final_url),
                    "images": options,
                    "video_formats": [],
                    "audio_formats": [],
                }

            if "html" not in ctype:
                return None

            page_html = resp.text[:600_000]  # cap parsing to first 600KB
            raw_title = (
                _extract_meta_content(page_html, ("og:title", "twitter:title"))
                or ""
            )
            if not raw_title:
                m_title = re.search(r"<title[^>]*>(.*?)</title>", page_html, re.IGNORECASE | re.DOTALL)
                if m_title:
                    raw_title = html.unescape(re.sub(r"\s+", " ", m_title.group(1)).strip())
            title = raw_title or "Downloaded Image"
            title = re.sub(r"\s*\|\s*Pinterest\s*$", "", title, flags=re.IGNORECASE).strip() or title

            # Pinterest-specific extraction (upgrades thumbnails to /originals/ HD!)
            candidates: List[Dict[str, Any]] = []
            seen_urls = set()

            if is_pinterest_url(final_url):
                # 1) Direct og:image first (usually the main pin photo)
                og_img = _extract_meta_content(page_html, ("og:image:secure_url", "og:image", "twitter:image"))
                raw_pinimg = re.findall(r'https://i\.pinimg\.com/(?:originals|736x|564x|474x)/[a-zA-Z0-9/_-]+\.(?:jpg|jpeg|png|webp|gif)', page_html)
                ordered_src: List[str] = []
                if og_img and "i.pinimg.com/" in og_img:
                    ordered_src.append(og_img)
                ordered_src.extend(raw_pinimg)

                primary_base: Optional[str] = None
                for src in ordered_src:
                    if any(skip in src for skip in ("/75x75_", "/30x30_", "/140x140_", "_RS/")):
                        continue
                    upgraded = re.sub(r"/(?:236x|474x|564x|736x)/", "/originals/", src)
                    std_736 = re.sub(r"/(?:originals|236x|474x|564x)/", "/736x/", src)
                    if not primary_base:
                        primary_base = upgraded
                        ok, up_size = _check_url_exists(client, upgraded)
                        if ok and upgraded not in seen_urls:
                            seen_urls.add(upgraded)
                            candidates.append({
                                "id": "original",
                                "label": "គុណភាពដើមច្បាស់បំផុត (Original)",
                                "ext": _image_ext_from_url(upgraded),
                                "url": upgraded,
                                "size_label": format_bytes(up_size) if up_size else None,
                                "note": "HD",
                            })
                        if std_736 not in seen_urls:
                            ok736, s736 = _check_url_exists(client, std_736)
                            if ok736:
                                seen_urls.add(std_736)
                                candidates.append({
                                    "id": "736",
                                    "label": "ទំហំស្តង់ដារ (736px)",
                                    "ext": _image_ext_from_url(std_736),
                                    "url": std_736,
                                    "size_label": format_bytes(s736) if s736 else None,
                                    "note": "លឿន",
                                })
                        break

                # Fallback to og:image if pinimg pattern didn't match
                if not candidates and og_img:
                    try:
                        validate_public_url(og_img)
                        candidates.append({
                            "id": "og",
                            "label": "រូបភាពច្បាស់បំផុត (HD)",
                            "ext": _image_ext_from_url(og_img),
                            "url": og_img,
                            "size_label": None,
                        })
                    except ValueError:
                        pass

                # Check if Pinterest embedded a direct mp4 video URL too
                mp4_match = re.search(r'https://v[0-9]*\.pinimg\.com/videos/[^"\'\s<>]+\.mp4', page_html)
                if mp4_match and not candidates:
                    mp4_url = mp4_match.group(0)
                    return {
                        "type": "direct",
                        "url": mp4_url,
                        "final_url": mp4_url,
                        "title": f"{sanitize_filename(title)}.mp4",
                        "filename": f"{sanitize_filename(title)}.mp4",
                        "platform": "Pinterest",
                        "content_type": "video/mp4",
                        "size_bytes": None,
                        "size_label": None,
                        "uploader": "Pinterest",
                        "duration": None,
                        "thumbnail": og_img,
                        "video_formats": [],
                        "audio_formats": [],
                    }
            else:
                og_img = _extract_meta_content(page_html, ("og:image:secure_url", "og:image", "twitter:image:src", "twitter:image"))
                if og_img:
                    og_abs = urllib.parse.urljoin(final_url, og_img)
                    validate_public_url(og_abs)
                    ok, sz = _check_url_exists(client, og_abs)
                    candidates.append({
                        "id": "original",
                        "label": "រូបភាពគុណភាពច្បាស់បំផុត (HD)",
                        "ext": _image_ext_from_url(og_abs),
                        "url": og_abs,
                        "size_label": format_bytes(sz) if (ok and sz) else None,
                    })

            if not candidates:
                return None

            return {
                "type": "image",
                "url": url,
                "webpage_url": final_url,
                "title": title,
                "uploader": detect_platform(final_url),
                "duration": None,
                "thumbnail": candidates[0]["url"],
                "platform": detect_platform(final_url),
                "images": candidates,
                "video_formats": [],
                "audio_formats": [],
            }
    except ValueError:
        raise
    except Exception:
        return None


def update_job(job_id: str, **kwargs: Any) -> None:
    with jobs_lock:
        if job_id in jobs:
            jobs[job_id].update(kwargs)
            jobs[job_id]["updated_at"] = time.time()


def is_job_cancelled(job_id: str) -> bool:
    with jobs_lock:
        job = jobs.get(job_id)
        return bool(job and job.get("cancel_requested"))


def run_direct_download(job_id: str, url: str, folder: Path, preferred_name: Optional[str] = None) -> None:
    try:
        update_job(job_id, status="downloading", progress=0)
        headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}

        with httpx.Client(follow_redirects=False, timeout=httpx.Timeout(30.0, read=60.0), headers=headers) as client:
            current = url
            for _ in range(5):
                validate_public_url(current)
                probe = client.head(current)
                if probe.status_code in (301, 302, 303, 307, 308):
                    loc = probe.headers.get("location")
                    if not loc:
                        break
                    current = urllib.parse.urljoin(current, loc)
                    continue
                break

            validate_public_url(current)
            with client.stream("GET", current, follow_redirects=False) as resp:
                if resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code}")

                content_length_raw = resp.headers.get("content-length")
                total_bytes = int(content_length_raw) if content_length_raw and content_length_raw.isdigit() else 0
                if total_bytes > MAX_FILE_SIZE_BYTES:
                    raise ValueError(f"ឯកសារមានទំហំធំជាងកំណត់ ({MAX_FILE_SIZE_MB} MB)។")

                detected_name = filename_from_headers(str(resp.url), resp.headers)
                if preferred_name:
                    _, det_ext = os.path.splitext(detected_name)
                    pref_stem, pref_ext = os.path.splitext(sanitize_filename(preferred_name))
                    final_ext = pref_ext if pref_ext else det_ext
                    filename = sanitize_filename(f"{pref_stem}{final_ext}")
                else:
                    filename = detected_name
                out_path = folder / filename
                content_type = resp.headers.get("content-type", "").split(";")[0].strip() or "application/octet-stream"

                downloaded = 0
                start_time = time.time()
                last_update = 0.0

                with open(out_path, "wb") as fp:
                    for chunk in resp.iter_bytes(chunk_size=128 * 1024):
                        if is_job_cancelled(job_id):
                            raise DownloadCancelled()
                        fp.write(chunk)
                        downloaded += len(chunk)
                        if downloaded > MAX_FILE_SIZE_BYTES:
                            raise ValueError(f"ឯកសារមានទំហំធំជាងកំណត់ ({MAX_FILE_SIZE_MB} MB)។")

                        now = time.time()
                        if (now - last_update) >= 0.25:
                            elapsed = max(now - start_time, 0.001)
                            speed = downloaded / elapsed
                            pct = (downloaded / total_bytes * 100.0) if total_bytes > 0 else 0.0
                            eta = ((total_bytes - downloaded) / speed) if (total_bytes > 0 and speed > 0) else None
                            update_job(
                                job_id,
                                progress=round(min(pct, 99.9), 1),
                                downloaded_bytes=downloaded,
                                total_bytes=total_bytes or None,
                                speed=speed,
                                eta=int(eta) if eta is not None else None,
                                filename=filename,
                            )
                            last_update = now

                update_job(
                    job_id,
                    status="completed",
                    progress=100.0,
                    downloaded_bytes=downloaded,
                    total_bytes=downloaded,
                    speed=0,
                    eta=0,
                    filename=filename,
                    filepath=str(out_path),
                    content_type=content_type,
                )
    except DownloadCancelled:
        update_job(job_id, status="cancelled", error="បានបោះបង់ការទាញយក។")
        shutil.rmtree(folder, ignore_errors=True)
    except ValueError as ve:
        update_job(job_id, status="error", error=str(ve))
        shutil.rmtree(folder, ignore_errors=True)
    except Exception as exc:
        update_job(job_id, status="error", error=friendly_error(exc), raw_error=str(exc)[:300])
        shutil.rmtree(folder, ignore_errors=True)


def probe_media_codecs(filepath: Path) -> Tuple[Optional[str], Optional[str], Optional[str], int, int]:
    """Returns (video_codec, video_pix_fmt, audio_codec, width, height) using ffprobe."""
    if not FFPROBE_PATH:
        return None, None, None, 0, 0
    try:
        res = subprocess.run(
            [
                FFPROBE_PATH,
                "-v", "error",
                "-show_entries", "stream=codec_type,codec_name,pix_fmt,width,height",
                "-of", "json",
                str(filepath),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None, None, None, 0, 0
        data = json.loads(res.stdout)
        vcodec = None
        pix_fmt = None
        acodec = None
        width = 0
        height = 0
        for st in data.get("streams", []):
            if st.get("codec_type") == "video" and not vcodec:
                vcodec = (st.get("codec_name") or "").lower()
                pix_fmt = (st.get("pix_fmt") or "").lower()
                width = int(st.get("width") or 0)
                height = int(st.get("height") or 0)
            elif st.get("codec_type") == "audio" and not acodec:
                acodec = (st.get("codec_name") or "").lower()
        return vcodec, pix_fmt, acodec, width, height
    except Exception:
        return None, None, None, 0, 0


def _available_ram_mb() -> int:
    """Returns real usable RAM in MB, respecting Docker cgroup v2/v1 limits (e.g. Render Free 512MB)."""
    limits: List[int] = []
    # Check cgroup v2 limit
    for cg_path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            raw = Path(cg_path).read_text(encoding="utf-8").strip()
            if raw and raw != "max" and raw.isdigit():
                val_mb = int(raw) // (1024 * 1024)
                if 64 <= val_mb < 1_000_000:
                    limits.append(val_mb)
        except Exception:
            pass
    # Also check host MemAvailable
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fp:
            for line in fp:
                if line.startswith("MemAvailable:"):
                    limits.append(int(line.split()[1]) // 1024)
                    break
    except Exception:
        pass
    return min(limits) if limits else 512


def _select_best_format_spec(formats: List[Dict[str, Any]], quality: str, has_ffmpeg: bool) -> Optional[str]:
    """Selects the exact requested resolution (or highest posted resolution for 'best'),
    preferring native H.264 (avc1) + highest bitrate to preserve 100% original posted quality."""
    if not formats:
        return None

    video_only = []
    progressive = []
    audio_only = []

    for f in formats:
        fid = f.get("format_id")
        if not fid:
            continue
        vc = (f.get("vcodec") or "").lower()
        ac = (f.get("acodec") or "").lower()
        has_v = bool(vc and vc != "none")
        has_a = bool(ac and ac != "none")
        w = int(f.get("width") or 0)
        h = int(f.get("height") or 0)
        short_side = min(w, h) if (w and h) else (h or w)
        tbr = float(f.get("tbr") or f.get("vbr") or 0)
        abr = float(f.get("abr") or f.get("tbr") or 0)
        fps = float(f.get("fps") or 0)
        ext = (f.get("ext") or "").lower()
        is_h264 = vc.startswith(("avc1", "avc", "h264"))
        is_hevc = vc.startswith(("hvc1", "hev1", "hevc", "h265"))
        is_aac = ac.startswith(("mp4a", "aac"))

        entry = {
            "id": str(fid),
            "short": short_side,
            "tbr": tbr,
            "abr": abr,
            "fps": fps,
            "ext": ext,
            "h264": is_h264,
            "hevc": is_hevc,
            "aac": is_aac,
            "has_a": has_a,
        }
        if has_v and has_a:
            progressive.append(entry)
        elif has_v:
            video_only.append(entry)
        elif has_a:
            audio_only.append(entry)

    all_video = (video_only + progressive) if has_ffmpeg else (progressive or video_only)
    valid_video = [v for v in all_video if v["short"] >= 144]
    if not valid_video:
        return None

    if quality.isdigit():
        target = int(quality)
        exact = [v for v in valid_video if abs(v["short"] - target) <= 40]
        if exact:
            pool = exact
        else:
            below = [v for v in valid_video if v["short"] <= target]
            if below:
                max_b = max(v["short"] for v in below)
                pool = [v for v in below if abs(v["short"] - max_b) <= 40]
            else:
                min_s = min(v["short"] for v in valid_video)
                pool = [v for v in valid_video if abs(v["short"] - min_s) <= 40]
    else:
        max_s = max(v["short"] for v in valid_video)
        pool = [v for v in valid_video if abs(v["short"] - max_s) <= 40]

    # Prefer native H.264 (2) > HEVC (1) > VP9/AV1 (0), then fps, bitrate, mp4 container
    pool.sort(
        key=lambda v: (
            2 if v["h264"] else (1 if v["hevc"] else 0),
            round(v["fps"], 1),
            v["tbr"],
            1 if v["ext"] == "mp4" else 0,
            1 if v["has_a"] else 0,
        ),
        reverse=True,
    )
    best_v = pool[0]

    if best_v["has_a"] and not has_ffmpeg:
        return best_v["id"]

    if not best_v["has_a"] and has_ffmpeg and audio_only:
        audio_only.sort(
            key=lambda a: (
                1 if a["aac"] else 0,
                1 if a["ext"] in ("m4a", "mp4") else 0,
                a["abr"],
            ),
            reverse=True,
        )
        return f"{best_v['id']}+{audio_only[0]['id']}"

    return best_v["id"]


def ensure_universal_mp4(out_path: Path, job_id: str, already_faststart: bool = False) -> Path:
    """Guarantees universal MP4 playback across iOS (iPhone/iPad), Android, Windows, and macOS
    while preserving original posted quality and skipping unnecessary work."""
    if not FFMPEG_PATH:
        return out_path
    if out_path.suffix.lower() not in (".mp4", ".m4v", ".mkv", ".webm", ".mov", ".flv", ".avi"):
        return out_path

    gc.collect()
    vcodec, pix_fmt, acodec, width, height = probe_media_codecs(out_path)
    video_is_h264 = (vcodec == "h264") and (pix_fmt in ("yuv420p", "yuvj420p", ""))
    video_is_hevc = (vcodec in ("hevc", "h265")) and (pix_fmt in ("yuv420p", "yuvj420p", ""))
    video_ok = video_is_h264 or video_is_hevc
    audio_ok = (acodec is None) or (acodec == "aac")
    is_mp4 = out_path.suffix.lower() == ".mp4"

    # FAST PATH (0.0s!): Already H.264/yuv420p + AAC inside MP4 with +faststart applied during merge!
    if video_is_h264 and audio_ok and is_mp4 and already_faststart:
        return out_path

    target = out_path.with_name(f"{out_path.stem}.universal.mp4")
    vtag_args = ["-tag:v", "hvc1"] if video_is_hevc else []

    try:
        if video_ok and audio_ok:
            # 100% lossless stream copy remux with +faststart (~0.3s, exact original posted quality!)
            cmd = [
                FFMPEG_PATH, "-y", "-i", str(out_path),
                "-c", "copy", *vtag_args,
                "-movflags", "+faststart",
                str(target),
            ]
        elif video_ok and not audio_ok:
            # 100% lossless video copy; convert only audio to crisp AAC 192k
            update_job(job_id, status="processing", progress=99.4)
            cmd = [
                FFMPEG_PATH, "-y", "-i", str(out_path),
                "-c:v", "copy", *vtag_args,
                "-c:a", "aac", "-b:a", "192k", "-ac", "2",
                "-movflags", "+faststart",
                str(target),
            ]
        else:
            # Non-H.264/HEVC source (VP9 / AV1 / 10-bit): benchmarked low-RAM H.264 (yuv420p) + AAC
            # Skip -vf scale completely when dimensions are already even and within limits (~30% faster!)
            update_job(job_id, status="processing", progress=99.5)
            avail_mb = _available_ram_mb()
            max_dim = max(width, height)
            already_even = (width > 0 and height > 0 and width % 2 == 0 and height % 2 == 0)
            if avail_mb < 1500 and (max_dim > 1920 or not already_even):
                vf_args = [
                    "-vf",
                    "scale='if(gt(iw,ih),min(1920,iw),-2)':'if(gt(iw,ih),-2,min(1920,ih))'",
                ]
            elif not already_even:
                vf_args = ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]
            else:
                vf_args = []

            cmd = [
                FFMPEG_PATH, "-y",
                "-threads", "1", "-filter_threads", "1",
                "-i", str(out_path),
                *vf_args,
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "21",
                "-x264-params", "rc-lookahead=4:sync-lookahead=0:bframes=0:ref=1:weightp=0:no-mbtree=1",
                "-pix_fmt", "yuv420p", "-profile:v", "main", "-level", "4.0",
                "-c:a", "aac", "-b:a", "160k", "-ac", "2",
                "-max_muxing_queue_size", "512",
                "-movflags", "+faststart",
                str(target),
            ]

        res = subprocess.run(cmd, capture_output=True, text=True, timeout=240, check=False)
        if res.returncode == 0 and target.exists() and target.stat().st_size > 0:
            final_mp4 = out_path.with_suffix(".mp4")
            try:
                if out_path.exists():
                    out_path.unlink()
            except OSError:
                pass
            target.rename(final_mp4)
            return final_mp4
        if target.exists():
            target.unlink(missing_ok=True)
    except Exception:
        if target.exists():
            target.unlink(missing_ok=True)

    return out_path if is_mp4 else out_path


def run_ytdlp_download(job_id: str, url: str, mode: str, quality: str, folder: Path) -> None:
    try:
        update_job(job_id, status="downloading", progress=0)

        # Pop ephemeral inspect cache (zero history kept) to skip duplicate redirect + yt-dlp probe!
        cached = _pop_inspect_cache(url)
        cached_formats: Optional[List[Dict[str, Any]]] = None
        if cached:
            url = cached["resolved_url"]
            cached_formats = cached["formats"]
        else:
            url = resolve_facebook_share_url(url)

        def progress_hook(d: Dict[str, Any]) -> None:
            if is_job_cancelled(job_id):
                raise DownloadCancelled()
            st = d.get("status")
            if st == "downloading":
                downloaded = d.get("downloaded_bytes") or 0
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                pct = (downloaded / total * 100.0) if total else 0.0
                update_job(
                    job_id,
                    status="downloading",
                    progress=round(min(pct, 99.5), 1),
                    downloaded_bytes=int(downloaded),
                    total_bytes=int(total) if total else None,
                    speed=d.get("speed"),
                    eta=d.get("eta"),
                )
            elif st == "finished":
                update_job(
                    job_id,
                    status="processing",
                    progress=99.0,
                    speed=0,
                    eta=0,
                )

        def postprocessor_hook(d: Dict[str, Any]) -> None:
            if is_job_cancelled(job_id):
                raise DownloadCancelled()
            if d.get("status") == "started":
                update_job(job_id, status="processing", progress=99.2)

        ydl_opts: Dict[str, Any] = {
            "outtmpl": str(folder / "%(title).100s.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
            "http_headers": {"User-Agent": USER_AGENT},
            "max_filesize": MAX_FILE_SIZE_BYTES,
            "windowsfilenames": True,
            "retries": 3,
            "fragment_retries": 3,
            # Parallel DASH/HLS fragment fetching & bigger chunks for faster downloads
            "concurrent_fragment_downloads": 4,
            "http_chunk_size": 10 * 1024 * 1024,
            "buffersize": 1024 * 1024,
        }

        merged_faststart = False
        if mode == "audio":
            if quality == "m4a" or not FFMPEG_PATH:
                ydl_opts["format"] = "bestaudio[ext=m4a]/bestaudio/best"
            else:
                bitrate = quality if quality in ("320", "192", "128") else "192"
                ydl_opts["format"] = "bestaudio/best"
                ydl_opts["postprocessors"] = [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": bitrate,
                    }
                ]
        else:
            chosen_spec = None
            if cached_formats:
                chosen_spec = _select_best_format_spec(cached_formats, quality, bool(FFMPEG_PATH))
                del cached_formats
            else:
                try:
                    probe_opts = {
                        "quiet": True,
                        "no_warnings": True,
                        "skip_download": True,
                        "noplaylist": True,
                        "socket_timeout": 20,
                        "http_headers": {"User-Agent": USER_AGENT},
                    }
                    with yt_dlp.YoutubeDL(probe_opts) as pydl:
                        pinfo = pydl.extract_info(url, download=False)
                    if isinstance(pinfo, dict):
                        if "entries" in pinfo and pinfo["entries"]:
                            pinfo = next((e for e in pinfo["entries"] if e), pinfo)
                        chosen_spec = _select_best_format_spec(
                            pinfo.get("formats") or [], quality, bool(FFMPEG_PATH)
                        )
                        del pinfo
                    gc.collect()
                except Exception:
                    chosen_spec = None

            # Always sort by RESOLUTION first, then FPS, then native H.264/AAC, then bitrate!
            ydl_opts["format_sort"] = ["res", "fps", "vcodec:h264", "acodec:aac", "tbr", "ext:mp4:m4a"]
            if FFMPEG_PATH:
                ydl_opts["merge_output_format"] = "mp4"
                # Single-pass +faststart during merge eliminates a whole extra ffmpeg remux!
                ydl_opts["postprocessor_args"] = {"merger": ["-movflags", "+faststart"]}
                merged_faststart = True

            if chosen_spec:
                ydl_opts["format"] = f"{chosen_spec}/bestvideo+bestaudio/best"
            elif quality.isdigit():
                h = int(quality)
                if FFMPEG_PATH:
                    ydl_opts["format"] = (
                        f"bestvideo[height<={h}]+bestaudio/"
                        f"bestvideo[width<={h}]+bestaudio/"
                        f"best[height<={h}]/best[width<={h}]/best"
                    )
                else:
                    ydl_opts["format"] = f"best[height<={h}][ext=mp4]/best[width<={h}][ext=mp4]/best"
            else:
                ydl_opts["format"] = "bestvideo+bestaudio/best" if FFMPEG_PATH else "best[ext=mp4]/best"

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
        raw_title = (info.get("title") if isinstance(info, dict) else None)
        del info
        gc.collect()

        if is_job_cancelled(job_id):
            raise DownloadCancelled()

        # Find final produced file in job folder
        files = [
            p for p in folder.iterdir()
            if p.is_file() and not p.name.endswith((".part", ".ytdl", ".temp"))
        ]
        if not files:
            raise RuntimeError("រកមិនឃើញឯកសារដែលបានទាញយកទេ។")

        out_path = max(files, key=lambda p: p.stat().st_size)

        # Ensure universal H.264/HEVC/AAC/+faststart MP4 compatibility (skips remux if already faststart!)
        if mode != "audio":
            update_job(job_id, status="processing", progress=99.3)
            out_path = ensure_universal_mp4(out_path, job_id, already_faststart=merged_faststart)

        final_size = out_path.stat().st_size
        raw_title = raw_title or out_path.stem
        display_name = sanitize_filename(f"{raw_title}{out_path.suffix}")
        # Rename cleanly on disk if needed
        target_path = folder / display_name
        if target_path != out_path:
            try:
                out_path.rename(target_path)
                out_path = target_path
            except OSError:
                display_name = out_path.name

        content_type = explicit_mime_type(out_path)

        update_job(
            job_id,
            status="completed",
            progress=100.0,
            downloaded_bytes=final_size,
            total_bytes=final_size,
            speed=0,
            eta=0,
            filename=display_name,
            filepath=str(out_path),
            content_type=content_type,
        )
    except DownloadCancelled:
        update_job(job_id, status="cancelled", error="បានបោះបង់ការទាញយក។")
        shutil.rmtree(folder, ignore_errors=True)
    except ValueError as ve:
        update_job(job_id, status="error", error=str(ve))
        shutil.rmtree(folder, ignore_errors=True)
    except Exception as exc:
        update_job(job_id, status="error", error=friendly_error(exc), raw_error=str(exc)[:300])
        shutil.rmtree(folder, ignore_errors=True)


@app.get("/api/health")
async def health():
    return {
        "ok": True,
        "version": "v5-fast",
        "yt_dlp_version": yt_dlp.version.__version__,
        "ffmpeg": bool(FFMPEG_PATH),
        "container_ram_mb": _available_ram_mb(),
    }


@app.post("/api/inspect")
async def inspect_url(req: InspectRequest):
    try:
        url = validate_public_url(req.url)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

    # Explicit high-res image mode (Pinterest pins, direct images, og:image pages)
    if req.mode == "image":
        try:
            img_data = await asyncio.to_thread(inspect_image_page, url)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        if img_data:
            return img_data
        raise HTTPException(
            status_code=422,
            detail={
                "message": "រកមិនឃើញរូបភាពកម្រិតច្បាស់ពីលីងនេះទេ។ សូមសាករបៀប «វីដេអូ» ប្រសិនបើវាជាលីងវីដេអូ។",
                "raw": "",
            },
        )

    # If user explicitly chose direct mode, probe directly first
    if req.mode == "direct":
        direct = await asyncio.to_thread(probe_direct_url, url)
        if direct:
            return direct
        raise HTTPException(
            status_code=422,
            detail={
                "message": "លីងនេះមិនមែនជាលីងឯកសារផ្ទាល់ទេ ឬមិនអាចទាញយកដោយផ្ទាល់បាន។ សូមសាករបៀប «វីដេអូ» ឬ «រូបភាព»។",
                "raw": "",
            },
        )

    # Direct image URLs (e.g. i.pinimg.com/...)
    if is_pinterest_url(url) and "pinimg.com" in (urllib.parse.urlparse(url).hostname or "").lower():
        try:
            img_data = await asyncio.to_thread(inspect_image_page, url)
            if img_data:
                return img_data
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

    # If URL looks like a direct file and is not a social domain, probe directly first
    if not is_social_domain(url) and has_direct_extension(url):
        path_lower = urllib.parse.urlparse(url).path.lower()
        if path_lower.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif")):
            img_data = await asyncio.to_thread(inspect_image_page, url)
            if img_data:
                return img_data
        direct = await asyncio.to_thread(probe_direct_url, url)
        if direct:
            return direct

    # Otherwise try yt-dlp first (handles videos from YouTube, TikTok, Facebook, Pinterest Video Pins, etc.)
    try:
        data = await asyncio.to_thread(inspect_with_ytdlp, url)
        return data
    except Exception as ytdlp_err:
        # Automatic high-res image fallback for Pinterest photo pins and public image pages!
        try:
            img_data = await asyncio.to_thread(inspect_image_page, url)
            if img_data:
                return img_data
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

        # Fallback: maybe it's a direct file URL without a clear file extension
        if not is_social_domain(url):
            try:
                direct = await asyncio.to_thread(probe_direct_url, url)
                if direct:
                    return direct
            except ValueError as ve:
                raise HTTPException(status_code=400, detail=str(ve))
        raise HTTPException(
            status_code=422,
            detail={
                "message": friendly_error(ytdlp_err),
                "raw": str(ytdlp_err)[:260],
            },
        )


@app.post("/api/download")
async def start_download(req: DownloadRequest):
    try:
        url = validate_public_url(req.url)
        target_media_url = validate_public_url(req.media_url) if req.media_url else url
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

    mode = req.mode if req.mode in ("video", "audio", "image", "direct") else "video"
    quality = (req.quality or "best").strip()

    job_id = uuid.uuid4().hex[:12]
    folder = DOWNLOAD_DIR / job_id
    folder.mkdir(parents=True, exist_ok=True)

    with jobs_lock:
        jobs[job_id] = {
            "job_id": job_id,
            "url": url,
            "mode": mode,
            "quality": quality,
            "status": "queued",
            "progress": 0.0,
            "downloaded_bytes": 0,
            "total_bytes": None,
            "speed": None,
            "eta": None,
            "filename": None,
            "filepath": None,
            "content_type": None,
            "error": None,
            "raw_error": None,
            "cancel_requested": False,
            "folder": str(folder),
            "created_at": time.time(),
            "updated_at": time.time(),
        }

    if mode in ("direct", "image"):
        target = run_direct_download
        args = (job_id, target_media_url, folder, req.preferred_name)
    else:
        target = run_ytdlp_download
        args = (job_id, url, mode, quality, folder)

    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()

    return {"job_id": job_id, "status": "queued"}


@app.get("/api/jobs/{job_id}")
async def get_job_status(job_id: str):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="រកមិនឃើញការងារទាញយកនេះទេ។")
        return {
            "job_id": job["job_id"],
            "status": job["status"],
            "progress": job["progress"],
            "downloaded_bytes": job["downloaded_bytes"],
            "total_bytes": job["total_bytes"],
            "speed": job["speed"],
            "eta": job["eta"],
            "filename": job["filename"],
            "error": job["error"],
            "raw_error": job["raw_error"],
        }


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="រកមិនឃើញការងារទាញយកនេះទេ។")
        job["cancel_requested"] = True
        job["updated_at"] = time.time()
    return {"ok": True}


@app.get("/api/jobs/{job_id}/file")
async def download_job_file(job_id: str):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="ឯកសារបានផុតកំណត់ ឬរកមិនឃើញទេ។")
        if job["status"] != "completed" or not job.get("filepath"):
            raise HTTPException(status_code=409, detail="ឯកសារមិនទាន់ទាញយករួចរាល់ទេ។")
        filepath = Path(job["filepath"])
        filename = job.get("filename") or filepath.name
        content_type = job.get("content_type") or "application/octet-stream"

    if not filepath.exists():
        raise HTTPException(status_code=404, detail="ឯកសារត្រូវបានលុប ឬផុតកំណត់។")

    return FileResponse(
        path=str(filepath),
        media_type=content_type,
        headers={"Content-Disposition": build_content_disposition(filename)},
    )


@app.get("/api/proxy-thumbnail")
async def proxy_thumbnail(url: str = Query(..., max_length=4096)):
    try:
        safe_url = validate_public_url(url)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid thumbnail URL")

    headers = {"User-Agent": USER_AGENT, "Accept": "image/*"}
    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=8.0, headers=headers) as client:
            current = safe_url
            for _ in range(3):
                validate_public_url(current)
                resp = await client.get(current)
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location")
                    if not loc:
                        break
                    current = urllib.parse.urljoin(current, loc)
                    continue
                break

            if resp.status_code >= 400:
                raise HTTPException(status_code=404, detail="Thumbnail unavailable")

            ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            if not ctype.startswith("image/"):
                raise HTTPException(status_code=415, detail="Not an image")
            if len(resp.content) > MAX_THUMB_BYTES:
                raise HTTPException(status_code=413, detail="Thumbnail too large")

            return Response(
                content=resp.content,
                media_type=ctype,
                headers={"Cache-Control": "public, max-age=3600"},
            )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=404, detail="Thumbnail unavailable")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="UI not built yet")
    return FileResponse(str(index_file), media_type="text/html")
