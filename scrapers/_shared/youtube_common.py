"""YouTube watch-page helpers shared by the comment and transcript scrapers.

Loaded by plain name (``import youtube_common``) because ``sources.load`` puts scrapers/_shared on sys.path.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

WATCH_URL = "https://www.youtube.com/watch?v={video_id}&hl=id&gl=ID"

ALLOWED_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
    "youtu.be",
    "www.youtu.be",
}

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def first_str(*values: Any) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def parse_count(raw: Any) -> int:
    """Ubah "1.856" / "1,856" / "(122.709)" menjadi int."""
    if raw is None:
        return 0
    try:
        if isinstance(raw, (int, float)):
            return int(raw)
        digits = re.sub(r"[^\d]", "", str(raw))
        return int(digits) if digits else 0
    except (TypeError, ValueError):
        return 0


def extract_video_id(value: str) -> str:
    """Ambil ID video 11 karakter dari link YouTube atau teks tempelan."""
    raw = (value or "").strip()
    if not raw:
        raise ValueError("Masukkan link video YouTube terlebih dahulu.")

    url_match = re.search(r"https?://[^\s<>\"']+", raw, re.I)
    if url_match:
        raw = url_match.group(0).rstrip(".,;)]}")
    elif VIDEO_ID_RE.match(raw):
        return raw
    elif re.match(
        r"^(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)/", raw, re.I
    ):
        raw = "https://" + raw
    else:
        raise ValueError(
            "Link tidak dikenali. Tempel link video YouTube "
            "(youtube.com/watch?v=…, youtu.be/…, atau youtube.com/shorts/…)."
        )

    parsed = urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError("Link harus diawali http:// atau https://.")
    if parsed.username or parsed.password:
        raise ValueError("Link tidak boleh memuat kredensial.")

    host = (parsed.hostname or "").lower().strip(".")
    if host not in ALLOWED_HOSTS:
        raise ValueError(
            "Hanya link YouTube (youtube.com atau youtu.be) yang didukung."
        )

    video_id = ""
    path = parsed.path or ""
    if host.endswith("youtu.be"):
        video_id = path.strip("/").split("/")[0]
    elif path.startswith("/watch"):
        video_id = (parse_qs(parsed.query).get("v") or [""])[0]
    elif path.startswith(("/shorts/", "/live/", "/embed/", "/v/")):
        video_id = path.strip("/").split("/")[1] if "/" in path.strip("/") else ""
    elif "v" in parse_qs(parsed.query):
        video_id = parse_qs(parsed.query)["v"][0]

    video_id = video_id.strip()
    if not VIDEO_ID_RE.match(video_id):
        raise ValueError(
            "ID video tidak valid. Pastikan link menunjuk ke satu video, "
            "bukan channel, playlist, atau halaman utama YouTube."
        )
    return video_id


def normalize_youtube_url(value: str) -> tuple[str, str]:
    """Kembalikan (URL tonton kanonik, ID video)."""
    video_id = extract_video_id(value)
    return WATCH_URL.format(video_id=video_id), video_id


def joined_text(value: Any) -> str:
    """Gabungkan simpleText / runs YouTube menjadi teks biasa."""
    if isinstance(value, str):
        return clean(value)
    if not isinstance(value, dict):
        return ""
    if isinstance(value.get("simpleText"), str):
        return clean(value["simpleText"])
    runs = value.get("runs")
    if isinstance(runs, list):
        return clean(
            "".join(
                str(run.get("text") or "")
                for run in runs
                if isinstance(run, dict)
            )
        )
    return ""


def extract_assignment(text: str, name: str) -> Optional[Any]:
    """Ambil objek JSON dari assignment seperti ``var ytInitialData = {...}``."""
    match = re.search(rf"{re.escape(name)}\s*=\s*\{{", text)
    if not match:
        return None
    start = match.end() - 1
    try:
        data, _ = json.JSONDecoder().raw_decode(text[start:])
        return data
    except (json.JSONDecodeError, ValueError):
        return None


def find_objects(root: Any, key: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            value = node.get(key)
            if isinstance(value, dict):
                found.append(value)
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(root)
    return found


def parse_video(
    initial: Any, player: Any, video_id: str, url: str
) -> dict[str, Any]:
    details = {}
    if isinstance(player, dict):
        details = player.get("videoDetails") or {}

    title = first_str(details.get("title"))
    author = first_str(details.get("author"))
    channel_id = first_str(details.get("channelId"))
    views = parse_count(details.get("viewCount"))
    try:
        length = int(details.get("lengthSeconds") or 0)
    except (TypeError, ValueError):
        length = 0

    thumbnail = ""
    thumbs = (details.get("thumbnail") or {}).get("thumbnails") or []
    if isinstance(thumbs, list) and thumbs:
        thumbnail = first_str(thumbs[-1].get("url"))

    date_text = ""
    channel_url = ""
    subscribers = ""

    for primary in find_objects(initial, "videoPrimaryInfoRenderer"):
        if not title:
            title = joined_text(primary.get("title"))
        if not date_text:
            date_text = joined_text(primary.get("dateText"))
        if not views:
            views = parse_count(joined_text(primary.get("viewCount")))

    for owner in find_objects(initial, "videoOwnerRenderer"):
        if not author:
            author = joined_text(owner.get("title"))
        if not channel_id:
            browse = (
                (owner.get("navigationEndpoint") or {}).get("browseEndpoint")
                or {}
            )
            channel_id = first_str(browse.get("browseId"))
            channel_url = first_str(browse.get("canonicalBaseUrl"))
        if not subscribers:
            subscribers = joined_text(owner.get("subscriberCountText"))

    if channel_url.startswith("/"):
        channel_url = "https://www.youtube.com" + channel_url
    if not channel_url and channel_id:
        channel_url = f"https://www.youtube.com/channel/{channel_id}"
    if not thumbnail:
        thumbnail = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"

    return {
        "video_id": video_id,
        "judul": title or f"Video {video_id}",
        "kanal": author,
        "kanal_id": channel_id,
        "kanal_url": channel_url,
        "pelanggan": subscribers,
        "penonton": views,
        "tanggal": date_text,
        "durasi_detik": length if length > 0 else 0,
        "thumbnail": thumbnail,
        "link": url,
    }


def playability_error(player: Any) -> Optional[str]:
    if not isinstance(player, dict):
        return None
    status = player.get("playabilityStatus") or {}
    code = clean(status.get("status")).upper()
    if code in ("", "OK", "LIVE_STREAM_OFFLINE"):
        return None
    if code in ("LOGIN_REQUIRED", "AGE_VERIFICATION_REQUIRED"):
        return "login_required"
    if code in ("ERROR", "UNPLAYABLE"):
        return "video_unavailable"
    return None


def page_text(response: Any) -> str:
    html_content = getattr(response, "html_content", None)
    if html_content is not None:
        text = str(html_content)
        if text:
            return text
    body = getattr(response, "body", b"") or b""
    if isinstance(body, (bytes, bytearray)):
        return bytes(body).decode("utf-8", "ignore")
    return str(body)


def load_watch_page(session: Any, url: str) -> str:
    response = session.get(
        url,
        timeout=30,
    )
    if getattr(response, "status", 0) != 200:
        raise RuntimeError(f"HTTP {getattr(response, 'status', '?')}")
    text = page_text(response)
    if not text:
        raise RuntimeError("Halaman video kosong.")
    return text
