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
import re
from typing import Any, Optional

from youtube_common import clean, extract_video_id, joined_text

MAX_VIDEOS = 50
WINDOW_MIN_S = 15.0
WINDOW_GAP_S = 1.5
WINDOW_MAX_S = 35.0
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
