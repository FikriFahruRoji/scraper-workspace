"""Unit tests for the YouTube transcript scraper (no browser, no network)."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from workspace_app import sources

FIXTURES = Path(__file__).parent / "fixtures" / "youtube_transkrip"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _load_scraper():
    """The module as sources.load would import it (scrapers/_shared on sys.path), before the app registers it."""
    path = sources.SCRAPERS / "youtube_transkrip" / "scraper.py"
    spec = importlib.util.spec_from_file_location("_test_youtube_transkrip", path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(sources.SHARED))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(sources.SHARED))
    return module


@pytest.fixture(scope="module")
def transkrip():
    return _load_scraper()


@pytest.fixture
def player_fixture():
    return fixture("player.json")


@pytest.fixture
def manual_fixture():
    return fixture("manual.json3.json")


# --------------------------------------------------------------------------- #
# Input and caption tracks
# --------------------------------------------------------------------------- #

def test_parse_videos_dedupes_and_limits(transkrip):
    text = "https://youtu.be/dQw4w9WgXcQ\nhttps://www.youtube.com/watch?v=dQw4w9WgXcQ, 9bZkp7q19f0"
    assert transkrip.parse_videos(text) == ["dQw4w9WgXcQ", "9bZkp7q19f0"]
    with pytest.raises(ValueError, match="minimal satu"):
        transkrip.parse_videos(" \n ,")
    with pytest.raises(ValueError, match="50"):
        transkrip.parse_videos("\n".join(f"{i:011d}".replace("0", "a") for i in range(51)))


def test_parse_videos_names_the_bad_line(transkrip):
    with pytest.raises(ValueError, match="vimeo"):
        transkrip.parse_videos("dQw4w9WgXcQ\nhttps://vimeo.com/1")


def test_pick_track_prefers_manual_then_language(transkrip):
    tracks = [{"bahasa": "en", "jenis": "manual"}, {"bahasa": "id", "jenis": "auto"},
              {"bahasa": "id-ID", "jenis": "manual"}]
    assert transkrip.pick_track(tracks, "id") == {"bahasa": "id-ID", "jenis": "manual"}
    assert transkrip.pick_track(tracks[:2], "id")["jenis"] == "auto"
    assert transkrip.pick_track(tracks[:1], "id")["bahasa"] == "en"
    assert transkrip.pick_track([], "id") is None


def test_caption_tracks_from_player(transkrip, player_fixture):
    tracks = transkrip.caption_tracks(player_fixture)
    assert [t["jenis"] for t in tracks] == ["manual", "auto"]
    assert tracks[0]["url"].startswith("https://") and tracks[1]["nama"] == "Indonesia (dibuat otomatis)"
    assert transkrip.caption_tracks({}) == []


# --------------------------------------------------------------------------- #
# json3 and splitting
# --------------------------------------------------------------------------- #

def test_json3_text_is_cleaned(transkrip):
    data = {"events": [{"tStartMs": 0, "dDurationMs": 2000, "segs": [{"utf8": "it&#39;s  ok\n&amp; jalan"}]},
                       {"tStartMs": 2000, "dDurationMs": 1000, "segs": [{"utf8": "[Musik]"}]},
                       {"tStartMs": 3000, "dDurationMs": 1000, "aAppend": 1, "segs": [{"utf8": "\n"}]}]}
    assert transkrip.parse_json3(data) == [(0.0, 2.0, "it's ok & jalan")]


def test_json3_auto_word_timing(transkrip):
    segments = transkrip.parse_json3(fixture("auto.json3.json"))
    assert segments == [(0.0, 1.8, "jadi kemarin kita bahas"), (2.1, 4.0, "harga beras yang naik"),
                        (20.0, 21.1, "terus di daerah")]


def test_manual_split_by_sentence(transkrip, manual_fixture):
    pieces = transkrip.split_track(transkrip.parse_json3(manual_fixture), "manual")
    assert [p[2] for p in pieces] == ["Halo semua.", "Hari ini kita bahas harga beras.", "Apakah naik?"]
    assert pieces[0][:2] == (0.0, 4.0)
    assert pieces[1][:2] == (0.0, 8.0)
    assert pieces[2][:2] == (4.0, 8.0)


def test_abbreviation_does_not_split(transkrip):
    segs = [(0.0, 3.0, "Kata dr. Budi, harga naik 2.5 persen. Lalu turun.")]
    assert [p[2] for p in transkrip.split_sentences(segs)] == ["Kata dr. Budi, harga naik 2.5 persen.", "Lalu turun."]


def test_auto_windows_cut_at_pause(transkrip):
    segs = [(float(t), t + 0.9, "kata") for t in range(0, 16)] + [(18.0, 19.0, "lanjut")]
    pieces = transkrip.window_segments(segs)
    assert [(p[0], p[1]) for p in pieces] == [(0.0, 15.9), (18.0, 19.0)]


def test_auto_windows_force_cut(transkrip):
    segs = [(t * 0.5, t * 0.5 + 0.5, "x") for t in range(100)]
    pieces = transkrip.window_segments(segs)
    assert len(pieces) > 1 and all(p[1] - p[0] <= 35.0 for p in pieces)
    assert sum(len(p[2].split()) for p in pieces) == 100


def test_manual_without_punctuation_falls_back_to_windows(transkrip):
    segs = [(t * 2.0, t * 2.0 + 2.0, "tanpa titik") for t in range(40)]
    pieces = transkrip.split_track(segs, "manual")
    assert len(pieces) > 1 and all(p[1] - p[0] <= 35.0 for p in pieces)
    assert sum(len(p[2].split()) for p in pieces) == 80


def test_auto_track_uses_windows(transkrip):
    pieces = transkrip.split_track(transkrip.parse_json3(fixture("auto.json3.json")), "auto")
    assert pieces == [(0.0, 21.1, "jadi kemarin kita bahas harga beras yang naik terus di daerah")]


def test_long_manual_sentence_does_not_repeat_neighbours(transkrip):
    segs = ([(0.0, 2.0, "Awal. tanpa")] + [(2.0 + 2 * i, 4.0 + 2 * i, "titik") for i in range(20)]
            + [(42.0, 44.0, "akhir. Berikut.")])
    pieces = transkrip.split_track(segs, "manual")
    words = " ".join(p[2] for p in pieces).split()
    assert words == "Awal. tanpa".split() + ["titik"] * 20 + "akhir. Berikut.".split()
    assert pieces[0][2] == "Awal." and pieces[-1][2] == "Berikut."
