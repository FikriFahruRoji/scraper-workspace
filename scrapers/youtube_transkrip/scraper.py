"""Transkrip video YouTube dari panel "Tampilkan transkrip", dipecah per kalimat.

Untuk tiap video, browser stealth membuka halaman tonton, membaca daftar caption dari
``ytInitialPlayerResponse``, lalu menekan tombol "Tampilkan transkrip" di deskripsi dan membaca baris
panel yang muncul (waktu mulai dan teks), persis seperti orang yang membuka panel itu.

Pemecahan: teks panel digabung lalu dipotong per kalimat. Kalimat yang lebih panjang dari
``WINDOW_MAX_S`` detik (biasanya teks tanpa tanda baca) dipotong ulang: di jeda ≥ ``WINDOW_GAP_S`` detik
(misalnya baris "[Musik]") setelah jendela ≥ ``WINDOW_MIN_S`` detik, paling panjang ``WINDOW_MAX_S``.

Catatan penting:
  - Panel memakai caption default video; bahasa lain tidak dapat dipilih dari panel versi sekarang.
  - Tata letak halaman YouTube dapat berubah kapan saja sehingga tombol atau panel tidak ditemukan.
  - Aplikasi tidak memakai login dan tidak melewati CAPTCHA, verifikasi usia, atau kontrol akses.
    Video tanpa caption dilewati; tidak ada speech-to-text.
  - Gunakan hanya untuk video publik yang Anda berhak akses dan patuhi Ketentuan Layanan YouTube.
"""

from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

from scrapling.fetchers import StealthySession
from youtube_common import (
    WATCH_URL,
    clean,
    extract_assignment,
    extract_video_id,
    joined_text,
    parse_video,
    playability_error,
)

MAX_VIDEOS = 50
WINDOW_MIN_S = 15.0
WINDOW_GAP_S = 1.5
WINDOW_MAX_S = 35.0
LAST_ROW_S = 5.0  # lama paling panjang baris terakhir panel (sisa video biasanya outro)
MAX_RUNTIME_MIN = 30  # batas keras satu proses, apa pun pengaturannya
PAGE_TIMEOUT_MS = 120_000
PANEL_WAIT_MS = 750
PANEL_TRIES = 20  # sekitar 15 detik menunggu panel terisi
CLICK_WAIT_MS = 1000
CLICK_TRIES = 15  # sekitar 15 detik menunggu tombol transkrip muncul

Segment = tuple[float, float, str]

_SPLIT_INPUT_RE = re.compile(r"[\s,;]+")
_NOISE_RE = re.compile(r"^\[[^\]]*\]$")
_SENTENCE_END_RE = re.compile(r"[.?!…]+[\"')\]]*(?=\s)")
_ABBREVIATIONS = {"dr", "dll", "dsb", "dst", "no", "hlm", "prof", "ir", "st", "jl", "bpk", "sdr", "mr", "mrs"}

# Buka deskripsi lalu tekan tombol transkrip. Mengembalikan "clicked" atau alasan gagal.
_CLICK_JS = r"""() => {
  const expand = document.querySelector('#description-inline-expander #expand, tp-yt-paper-button#expand');
  if (expand) expand.click();
  const button = [...document.querySelectorAll('button')].find(
    (b) => /tampilkan transkrip|show transcript/i.test(b.getAttribute('aria-label') || b.innerText || ''));
  if (!button) return 'no button';
  button.scrollIntoView();
  button.click();
  return 'clicked';
}"""

# Baris panel transkrip: [{waktu, teks}]. Panel versi lama (ytd-transcript-segment-renderer) juga dibaca.
_ITEMS_JS = r"""() => {
  const text = (el) => (el ? el.innerText || el.textContent || '' : '').trim();
  const modern = [...document.querySelectorAll('transcript-segment-view-model')].map((row) => ({
    waktu: text(row.querySelector('.ytwTranscriptSegmentViewModelTimestamp')),
    teks: text(row.querySelector('span[role="text"]')),
  }));
  if (modern.length) return modern;
  return [...document.querySelectorAll('ytd-transcript-segment-renderer')].map((row) => ({
    waktu: text(row.querySelector('.segment-timestamp')),
    teks: text(row.querySelector('.segment-text')),
  }));
}"""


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


def default_track(player: Any) -> Optional[dict]:
    """Caption yang ditampilkan panel: caption default trek audio utama, atau manual pertama, atau yang pertama."""
    tracks = caption_tracks(player)
    if not tracks:
        return None
    renderer = (player.get("captions") or {}).get("playerCaptionsTracklistRenderer") or {}
    audio = renderer.get("audioTracks") or []
    try:
        index = audio[int(renderer.get("defaultAudioTrackIndex") or 0)]["defaultCaptionTrackIndex"]
        return tracks[int(index)]
    except (IndexError, KeyError, TypeError, ValueError):
        return next((track for track in tracks if track["jenis"] == "manual"), tracks[0])


# --------------------------------------------------------------------------- #
# Panel rows
# --------------------------------------------------------------------------- #

def parse_timestamp(text: str) -> float:
    """Detik dari waktu panel: "0.18" atau "0:18" (menit, detik), "1.02.03" (jam, menit, detik)."""
    parts = re.split(r"[.:]", clean(text))
    if not 2 <= len(parts) <= 3 or not all(part.isdigit() for part in parts):
        raise ValueError(f"Waktu tidak dikenali: {text!r}")
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return float(seconds)


def panel_segments(items: list[dict], length_s: float = 0) -> list[Segment]:
    """Baris panel menjadi (mulai, selesai, teks).

    Selesai = mulai baris panel berikutnya, termasuk baris derau seperti "[Musik]" yang lalu dibuang, sehingga
    jeda musik menjadi jeda bicara. Baris terakhir paling lama ``LAST_ROW_S`` detik dan tidak melewati durasi video.
    """
    rows: list[tuple[float, str]] = []
    for item in items or []:
        try:
            start = parse_timestamp(item.get("waktu") or "")
        except ValueError:
            continue
        rows.append((start, clean(item.get("teks"))))
    segments: list[Segment] = []
    for index, (start, text) in enumerate(rows):
        if not text or _NOISE_RE.match(text):
            continue
        if index + 1 < len(rows):
            end = rows[index + 1][0]
        else:
            end = start + LAST_ROW_S
            if length_s and start < length_s < end:
                end = float(length_s)
        segments.append((start, end, text))
    return segments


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


def split_track(segments: list[Segment]) -> list[Segment]:
    """Per kalimat; kalimat yang lebih panjang dari WINDOW_MAX_S detik dipotong per jeda bicara."""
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


def _read_panel(page: Any) -> list[dict]:
    """Baris panel setelah jumlahnya berhenti bertambah; kosong kalau panel tidak terisi."""
    items: list[dict] = []
    for _ in range(PANEL_TRIES):
        page.wait_for_timeout(PANEL_WAIT_MS)
        found = page.evaluate(_ITEMS_JS) or []
        if found and len(found) == len(items):
            return found
        items = found
    return items


def _transcribe(session: Any, video_id: str, log: Callable[[str], None]) -> tuple[dict, list[dict]]:
    """(status video, baris) untuk satu video."""
    info = {"video_id": video_id, "judul_video": "", "status": "gagal", "jenis_caption": "", "bahasa": "", "baris": 0}
    state: dict[str, Any] = {}

    def action(page: Any) -> None:
        player = extract_assignment(page.content(), "ytInitialPlayerResponse")
        state["player"] = player
        if not isinstance(player, dict) or playability_error(player) or default_track(player) is None:
            return
        for _ in range(CLICK_TRIES):
            state["click"] = page.evaluate(_CLICK_JS)
            if state["click"] == "clicked":
                break
            page.wait_for_timeout(CLICK_WAIT_MS)
        if state["click"] == "clicked":
            state["items"] = _read_panel(page)

    session.fetch(WATCH_URL.format(video_id=video_id), page_action=action, timeout=PAGE_TIMEOUT_MS)
    player = state.get("player")
    if not isinstance(player, dict):
        log(f"⚠️ {video_id}: data halaman YouTube tidak ditemukan.")
        return info, []
    info["judul_video"] = parse_video({}, player, video_id, "")["judul"]
    blocked = playability_error(player)
    if blocked:
        info["status"] = "perlu_login" if blocked == "login_required" else "tidak_tersedia"
        log(f"⚠️ {video_id}: {STATUS_TEXT[info['status']]}, dilewati.")
        return info, []
    track = default_track(player)
    if track is None:
        info["status"] = "tanpa_caption"
        log(f"⚠️ {video_id}: video ini tidak punya caption, dilewati.")
        return info, []
    info.update(jenis_caption=track["jenis"], bahasa=track["bahasa"])
    if state.get("click") != "clicked":
        log(f"⚠️ {video_id}: tombol \"Tampilkan transkrip\" tidak ditemukan.")
        return info, []
    try:
        length = float((player.get("videoDetails") or {}).get("lengthSeconds") or 0)
    except (TypeError, ValueError):
        length = 0.0
    pieces = split_track(panel_segments(state.get("items") or [], length))
    rows = _rows(video_id, player, track, pieces)
    if not rows:
        log(f"⚠️ {video_id}: panel transkrip kosong.")
        return info, []
    info.update(status="ok", baris=len(rows))
    log(f"✅ {info['judul_video']}: {len(rows)} baris (caption {track['jenis']}, {track['bahasa']}).")
    return info, rows


def _summary(videos: list[dict], rows: list[dict], total: int) -> str:
    done = sum(video["status"] == "ok" for video in videos)
    failed = [f"{video['video_id']} ({STATUS_TEXT[video['status']]})" for video in videos if video["status"] != "ok"]
    text = f"{done} dari {total} video berhasil ({len(rows)} baris)."
    return text + (f" Gagal: {', '.join(failed)}." if failed else "")


def scrape_transcripts(url_input: str, *, max_minutes: int = 10, headless: bool = True, real_chrome: bool = True,
                       log_cb: Optional[Callable[[str], None]] = None, stop_event: Optional[Any] = None,
                       checkpoint_cb: Optional[Callable[[list], None]] = None, **_ignored: Any) -> dict:
    """Ambil transkrip beberapa video YouTube menjadi satu dataset, satu baris per kalimat.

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
    log(f"🎬 {len(video_ids)} video")
    with StealthySession(headless=headless, real_chrome=real_chrome, locale="id-ID") as session:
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
                info, found = _transcribe(session, video_id, log)
            except Exception as exc:  # noqa: BLE001
                info = {"video_id": video_id, "judul_video": "", "status": "gagal", "jenis_caption": "",
                        "bahasa": "", "baris": 0}
                found = []
                log(f"⚠️ {video_id}: gagal diambil ({str(exc).splitlines()[0][:200]}).")
            videos.append(info)
            rows.extend(found)
            if found and checkpoint_cb:
                checkpoint_cb(list(rows))

    result.update(rows=rows, videos=videos, message=_summary(videos, rows, len(video_ids)))
    if result["stop_reason"] == "waktu":
        result["message"] = f"Batas waktu {limit_min} menit tercapai. " + result["message"]
    if not rows and result["stop_reason"] == "selesai":
        result["error"] = result["message"]  # ditampilkan apa adanya: video mana yang gagal dan kenapa
    return result
