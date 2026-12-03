"""Transkrip (caption) video YouTube, dipecah per kalimat atau per jeda bicara.

Caption diambil dari daftar ``captionTracks`` di halaman tonton (``ytInitialPlayerResponse``),
lalu isinya dibaca dalam format ``json3`` lewat browser stealth yang sama dengan scraper komentar.

Pemecahan:
  - Caption **manual** (bertanda baca) dipotong per kalimat. Kalimat yang lebih panjang dari
    ``WINDOW_MAX_S`` dipotong ulang per jeda bicara.
  - Caption **otomatis** (tanpa tanda baca) digabung menjadi jendela: dipotong di jeda
    ≥ ``WINDOW_GAP_S`` detik setelah jendela ≥ ``WINDOW_MIN_S`` detik, paling panjang ``WINDOW_MAX_S``.

Catatan penting:
  - Endpoint caption YouTube tidak terdokumentasi resmi dan dapat berubah kapan saja.
  - Aplikasi tidak memakai login dan tidak melewati CAPTCHA, verifikasi usia, atau kontrol akses.
    Video tanpa caption dilewati; tidak ada speech-to-text.
  - Gunakan hanya untuk video publik yang Anda berhak akses dan patuhi Ketentuan Layanan YouTube.
"""

from __future__ import annotations

import html
import json
import re
import time
from datetime import datetime
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

from stealth_transport import StealthTransport
from youtube_common import (
    WATCH_URL,
    clean,
    extract_assignment,
    extract_video_id,
    joined_text,
    load_watch_page,
    parse_video,
    playability_error,
)

MAX_VIDEOS = 50
WINDOW_MIN_S = 15.0
WINDOW_GAP_S = 1.5
WINDOW_MAX_S = 35.0
MAX_RUNTIME_MIN = 30  # batas keras satu proses, apa pun pengaturannya
WORD_TAIL_S = 0.5  # perkiraan lama kata terakhir pada caption otomatis yang berwaktu per kata

Segment = tuple[float, float, str]

_SPLIT_INPUT_RE = re.compile(r"[\s,;]+")
_NOISE_RE = re.compile(r"^\[[^\]]*\]$")
_SENTENCE_END_RE = re.compile(r"[.?!…]+[\"')\]]*(?=\s)")
_ABBREVIATIONS = {"dr", "dll", "dsb", "dst", "no", "hlm", "prof", "ir", "st", "jl", "bpk", "sdr", "mr", "mrs"}


# --------------------------------------------------------------------------- #
# Input
# --------------------------------------------------------------------------- #

def parse_videos(text: str) -> list[str]:
    """ID video dari link atau ID, dipisah baris, koma, titik koma, atau spasi; urutan dijaga, duplikat dibuang."""
    ids: list[str] = []
    for item in _SPLIT_INPUT_RE.split(text or ""):
        if not item:
            continue
        try:
            video_id = extract_video_id(item)
        except ValueError as exc:
            raise ValueError(f"{item}: {exc}") from None
        if video_id not in ids:
            ids.append(video_id)
    if not ids:
        raise ValueError("Masukkan minimal satu link video YouTube.")
    if len(ids) > MAX_VIDEOS:
        raise ValueError(f"Maksimal {MAX_VIDEOS} video per pengambilan; ada {len(ids)} video.")
    return ids


# --------------------------------------------------------------------------- #
# Caption tracks
# --------------------------------------------------------------------------- #

def caption_tracks(player: Any) -> list[dict]:
    """Daftar caption yang tersedia untuk video, dari ytInitialPlayerResponse."""
    if not isinstance(player, dict):
        return []
    renderer = (player.get("captions") or {}).get("playerCaptionsTracklistRenderer") or {}
    tracks = []
    for track in renderer.get("captionTracks") or []:
        if not isinstance(track, dict) or not track.get("baseUrl"):
            continue
        tracks.append({
            "url": track["baseUrl"],
            "bahasa": clean(track.get("languageCode")),
            "nama": joined_text(track.get("name")),
            "jenis": "auto" if track.get("kind") == "asr" else "manual",
        })
    return tracks


def _base_language(code: str) -> str:
    return (code or "").split("-")[0].lower()


def pick_track(tracks: list[dict], language: str = "id") -> Optional[dict]:
    """Manual berbahasa ``language``, lalu otomatis berbahasa itu, lalu manual apa saja, lalu otomatis apa saja."""
    wanted = _base_language(language)
    for same_language, jenis in ((True, "manual"), (True, "auto"), (False, "manual"), (False, "auto")):
        for track in tracks:
            if track.get("jenis") == jenis and (not same_language or _base_language(track.get("bahasa")) == wanted):
                return track
    return None


# --------------------------------------------------------------------------- #
# json3
# --------------------------------------------------------------------------- #

def parse_json3(data: Any) -> list[Segment]:
    """Potongan caption (mulai, selesai, teks) dengan teks yang sudah dibersihkan."""
    cues: list[list] = []
    for event in (data or {}).get("events") or []:
        segs = event.get("segs")
        if not segs or event.get("aAppend"):
            continue
        text = clean(html.unescape("".join(str(seg.get("utf8") or "") for seg in segs)))
        if not text or _NOISE_RE.match(text):
            continue
        start = int(event.get("tStartMs") or 0) / 1000
        if len(segs) > 1:
            end = start + int(segs[-1].get("tOffsetMs") or 0) / 1000 + WORD_TAIL_S
        else:
            end = start + int(event.get("dDurationMs") or 0) / 1000
        cues.append([start, end, text])
    for current, following in zip(cues, cues[1:]):
        current[1] = min(current[1], following[0])
    return [(round(start, 3), round(end, 3), text) for start, end, text in cues]


# --------------------------------------------------------------------------- #
# Splitting
# --------------------------------------------------------------------------- #

def _sentence_spans(text: str) -> list[tuple[int, int]]:
    """(awal, akhir) karakter tiap kalimat di ``text``."""
    spans, start = [], 0
    for match in _SENTENCE_END_RE.finditer(text):
        word = text[start:match.start()].rsplit(" ", 1)[-1].lower()
        if match.group(0) == "." and word in _ABBREVIATIONS:
            continue
        spans.append((start, match.end()))
        start = match.end()
        while start < len(text) and text[start] == " ":
            start += 1
    if start < len(text):
        spans.append((start, len(text)))
    return spans


def _sentences_with_cues(segments: list[Segment]) -> list[tuple[Segment, list[Segment]]]:
    """Tiap kalimat beserta potongan caption yang dilaluinya, teksnya dipangkas ke bagian kalimat itu saja."""
    offsets, parts, position = [], [], 0
    for segment in segments:
        offsets.append((position, position + len(segment[2])))
        parts.append(segment[2])
        position += len(segment[2]) + 1
    text = " ".join(parts)
    result = []
    for begin, finish in _sentence_spans(text):
        covered = []
        for (start, end, part), (low, high) in zip(segments, offsets):
            if low < finish and high > begin:
                clipped = part[max(begin, low) - low:min(finish, high) - low].strip()
                if clipped:
                    covered.append((start, end, clipped))
        sentence = text[begin:finish].strip()
        if covered and sentence:
            result.append(((covered[0][0], covered[-1][1], sentence), covered))
    return result


def split_sentences(segments: list[Segment]) -> list[Segment]:
    """Satu potongan per kalimat; waktunya dari potongan caption pertama dan terakhir yang dilaluinya."""
    return [sentence for sentence, _ in _sentences_with_cues(segments)]


def window_segments(segments: list[Segment]) -> list[Segment]:
    """Gabungkan potongan caption menjadi jendela yang dipotong di jeda bicara."""
    pieces: list[Segment] = []
    current: list[Segment] = []
    for index, segment in enumerate(segments):
        current.append(segment)
        length = current[-1][1] - current[0][0]
        following = segments[index + 1] if index + 1 < len(segments) else None
        if (following is None or length >= WINDOW_MAX_S
                or (length >= WINDOW_MIN_S and following[0] - segment[1] >= WINDOW_GAP_S)
                or following[1] - current[0][0] > WINDOW_MAX_S):
            pieces.append((current[0][0], current[-1][1], " ".join(part[2] for part in current)))
            current = []
    return pieces


def split_track(segments: list[Segment], jenis: str) -> list[Segment]:
    """Manual: per kalimat, kalimat yang terlalu panjang dipotong per jeda. Otomatis: per jeda."""
    if jenis != "manual":
        return window_segments(segments)
    pieces: list[Segment] = []
    for sentence, covered in _sentences_with_cues(segments):
        if sentence[1] - sentence[0] > WINDOW_MAX_S and len(covered) > 1:
            pieces.extend(window_segments(covered))
        else:
            pieces.append(sentence)
    return pieces


# --------------------------------------------------------------------------- #
# Scraping
# --------------------------------------------------------------------------- #

COLUMNS = ("video_id", "judul_video", "channel", "tanggal_upload", "url", "bahasa", "jenis_caption",
           "urutan", "mulai_detik", "selesai_detik", "teks")
STATUS_TEXT = {"tanpa_caption": "tanpa caption", "perlu_login": "perlu login/verifikasi usia",
               "tidak_tersedia": "video tidak tersedia", "gagal": "gagal diambil"}
_JAKARTA = ZoneInfo("Asia/Jakarta")


def _upload_date(player: Any) -> str:
    micro = ((player or {}).get("microformat") or {}).get("playerMicroformatRenderer") or {}
    return clean(micro.get("publishDate") or micro.get("uploadDate"))[:10]


def _rows(video_id: str, player: Any, track: dict, pieces: list[Segment]) -> list[dict]:
    video = parse_video({}, player, video_id, WATCH_URL.format(video_id=video_id))
    uploaded = _upload_date(player)
    return [dict(zip(COLUMNS, (
        video_id, video["judul"], video["kanal"], uploaded,
        f"https://www.youtube.com/watch?v={video_id}&t={int(start)}s",
        track["bahasa"], track["jenis"], index, round(start, 1), round(end, 1), text,
    ))) for index, (start, end, text) in enumerate(pieces, 1)]


def _transcribe(session: Any, video_id: str, language: str, log: Callable[[str], None]) -> tuple[dict, list[dict]]:
    """(status video, baris) untuk satu video."""
    info = {"video_id": video_id, "judul_video": "", "status": "gagal", "jenis_caption": "", "bahasa": "", "baris": 0}
    player = extract_assignment(load_watch_page(session, WATCH_URL.format(video_id=video_id)),
                                "ytInitialPlayerResponse")
    if not isinstance(player, dict):
        log(f"⚠️ {video_id}: data halaman YouTube tidak ditemukan.")
        return info, []
    info["judul_video"] = parse_video({}, player, video_id, "")["judul"]
    blocked = playability_error(player)
    if blocked:
        info["status"] = "perlu_login" if blocked == "login_required" else "tidak_tersedia"
        log(f"⚠️ {video_id}: {STATUS_TEXT[info['status']]}, dilewati.")
        return info, []
    track = pick_track(caption_tracks(player), language)
    if track is None:
        info["status"] = "tanpa_caption"
        log(f"⚠️ {video_id}: video ini tidak punya caption, dilewati.")
        return info, []
    info.update(jenis_caption=track["jenis"], bahasa=track["bahasa"])
    response = session.get(track["url"] + "&fmt=json3", timeout=30)
    body = getattr(response, "text", "") or ""
    if getattr(response, "status", 0) != 200 or not body.strip():
        log(f"⚠️ {video_id}: YouTube mengembalikan caption kosong.")
        return info, []
    pieces = split_track(parse_json3(json.loads(body)), track["jenis"])
    rows = _rows(video_id, player, track, pieces)
    info.update(status="ok" if rows else "gagal", baris=len(rows))
    log(f"✅ {info['judul_video']}: {len(rows)} baris (caption {track['jenis']}, {track['bahasa']}).")
    return info, rows


def _summary(videos: list[dict], rows: list[dict], total: int) -> str:
    done = sum(video["status"] == "ok" for video in videos)
    failed = [f"{video['video_id']} ({STATUS_TEXT[video['status']]})" for video in videos if video["status"] != "ok"]
    text = f"{done} dari {total} video berhasil ({len(rows)} baris)."
    return text + (f" Gagal: {', '.join(failed)}." if failed else "")


def scrape_transcripts(url_input: str, *, language: str = "id", max_minutes: int = 10,
                       headless: bool = True, real_chrome: bool = True,
                       log_cb: Optional[Callable[[str], None]] = None, stop_event: Optional[Any] = None,
                       checkpoint_cb: Optional[Callable[[list], None]] = None, **_ignored: Any) -> dict:
    """Ambil transkrip beberapa video YouTube menjadi satu dataset, satu baris per kalimat atau jendela.

    Mengembalikan dict berisi ``rows``, ``videos`` (status tiap video), ``stop_reason``
    (``selesai``, ``dihentikan``, atau ``waktu``), ``error``, ``message``, dan ``diambil_pada``.
    """
    def log(message: str) -> None:
        if log_cb:
            try:
                log_cb(message)
            except Exception:  # noqa: BLE001
                pass

    result: dict[str, Any] = {"rows": [], "videos": [], "stop_reason": "selesai", "error": None, "message": "",
                              "diambil_pada": datetime.now(tz=_JAKARTA).isoformat(timespec="seconds")}
    try:
        video_ids = parse_videos(url_input)
    except ValueError as exc:
        result.update(error="invalid_url", message=str(exc))
        return result

    limit_min = min(int(max_minutes or 0) or MAX_RUNTIME_MIN, MAX_RUNTIME_MIN)
    started = time.monotonic()
    rows: list[dict] = []
    videos: list[dict] = []
    log(f"🎬 {len(video_ids)} video, bahasa caption: {language or 'id'}")
    with StealthTransport(headless=headless, real_chrome=real_chrome, timeout=30) as session:
        for number, video_id in enumerate(video_ids, 1):
            if stop_event is not None and stop_event.is_set():
                result["stop_reason"] = "dihentikan"
                log("⏹️ Dihentikan.")
                break
            if (time.monotonic() - started) / 60 >= limit_min:
                result["stop_reason"] = "waktu"
                log(f"⏱️ Batas waktu {limit_min} menit tercapai.")
                break
            log(f"🔗 [{number}/{len(video_ids)}] {video_id}")
            try:
                info, found = _transcribe(session, video_id, language or "id", log)
            except Exception as exc:  # noqa: BLE001
                info = {"video_id": video_id, "judul_video": "", "status": "gagal", "jenis_caption": "",
                        "bahasa": "", "baris": 0}
                found = []
                log(f"⚠️ {video_id}: gagal diambil ({exc}).")
            videos.append(info)
            rows.extend(found)
            if found and checkpoint_cb:
                checkpoint_cb(list(rows))

    result.update(rows=rows, videos=videos, message=_summary(videos, rows, len(video_ids)))
    if result["stop_reason"] == "waktu":
        result["message"] = f"Batas waktu {limit_min} menit tercapai. " + result["message"]
    if not rows and result["stop_reason"] == "selesai":
        result["error"] = "tanpa_hasil"
    return result
