"""Unit tests for the YouTube transcript scraper (no browser, no network)."""
import json
from pathlib import Path

import pandas as pd
import pytest

from workspace_app import sources

FIXTURES = Path(__file__).parent / "fixtures" / "youtube_transkrip"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def transkrip():
    return sources.load("youtube_transkrip")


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


# --------------------------------------------------------------------------- #
# scrape_transcripts with a fake browser transport
# --------------------------------------------------------------------------- #

VIDEO_A, VIDEO_B, VIDEO_C = "dQw4w9WgXcQ", "9bZkp7q19f0", "kJQP7kiw5Fk"


def make_player(video_id, captions=True, status="OK"):
    player = fixture("player.json")
    player["playabilityStatus"]["status"] = status
    player["videoDetails"].update(videoId=video_id, title=f"Video {video_id}")
    if captions:
        for track in player["captions"]["playerCaptionsTracklistRenderer"]["captionTracks"]:
            track["baseUrl"] = track["baseUrl"].replace(VIDEO_A, video_id)
    else:
        del player["captions"]
    return player


class FakeTransport:
    """Answers watch pages from `players` and caption URLs from `captions`, recording every URL."""

    def __init__(self, players, captions, on_get=None):
        self.players, self.captions, self.on_get, self.urls = players, captions, on_get, []

    def __call__(self, **_options):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def get(self, url, timeout=30):
        from types import SimpleNamespace
        self.urls.append(url)
        if "/watch?" in url:
            video_id = url.split("v=")[1][:11]
            text = "<html><script>var ytInitialPlayerResponse = " + json.dumps(self.players[video_id]) + ";</script>"
        else:
            video_id = url.split("v=")[1][:11]
            text = self.captions.get(video_id, "")
        if self.on_get:
            self.on_get(url)
        return SimpleNamespace(status=200, html_content=text, body=text.encode(), text=text)


MANUAL_TEXT = (FIXTURES / "manual.json3.json").read_text(encoding="utf-8")


@pytest.fixture
def fake(transkrip, monkeypatch):
    def install(players, captions, on_get=None):
        transport = FakeTransport(players, captions, on_get)
        monkeypatch.setattr(transkrip, "StealthTransport", transport)
        return transport
    return install


COLUMNS = ["video_id", "judul_video", "channel", "tanggal_upload", "url", "bahasa", "jenis_caption",
           "urutan", "mulai_detik", "selesai_detik", "teks"]


def test_collects_rows_for_each_video(transkrip, fake):
    fake({VIDEO_A: make_player(VIDEO_A), VIDEO_B: make_player(VIDEO_B)}, {VIDEO_A: MANUAL_TEXT, VIDEO_B: MANUAL_TEXT})
    saved = []
    result = transkrip.scrape_transcripts(f"{VIDEO_A}\n{VIDEO_B}", checkpoint_cb=saved.append)
    rows = result["rows"]
    assert result["error"] is None and result["stop_reason"] == "selesai"
    assert all(list(row) == COLUMNS for row in rows)
    assert [row["urutan"] for row in rows] == [1, 2, 3, 1, 2, 3]
    assert rows[0]["tanggal_upload"] == "2026-11-30" and rows[0]["channel"] == "Kanal Berita"
    assert rows[0]["jenis_caption"] == "manual" and rows[0]["bahasa"] == "id"
    assert rows[2]["url"] == f"https://www.youtube.com/watch?v={VIDEO_A}&t=4s"
    assert (rows[2]["mulai_detik"], rows[2]["selesai_detik"], rows[2]["teks"]) == (4.0, 8.0, "Apakah naik?")
    assert saved and len(saved[-1]) == 6
    assert [video["status"] for video in result["videos"]] == ["ok", "ok"]


def test_caption_url_requests_json3(transkrip, fake):
    transport = fake({VIDEO_A: make_player(VIDEO_A)}, {VIDEO_A: MANUAL_TEXT})
    transkrip.scrape_transcripts(VIDEO_A)
    caption_urls = [url for url in transport.urls if "timedtext" in url]
    assert len(caption_urls) == 1 and "fmt=json3" in caption_urls[0] and "tlang" not in caption_urls[0]


def test_one_failed_video_does_not_fail_the_job(transkrip, fake):
    fake({VIDEO_A: make_player(VIDEO_A, captions=False), VIDEO_B: make_player(VIDEO_B, status="LOGIN_REQUIRED"),
          VIDEO_C: make_player(VIDEO_C)}, {VIDEO_C: MANUAL_TEXT})
    result = transkrip.scrape_transcripts(f"{VIDEO_A} {VIDEO_B} {VIDEO_C}")
    assert result["error"] is None
    assert {row["video_id"] for row in result["rows"]} == {VIDEO_C}
    assert [video["status"] for video in result["videos"]] == ["tanpa_caption", "perlu_login", "ok"]
    assert VIDEO_A in result["message"] and VIDEO_B in result["message"]


def test_all_failed_is_an_error(transkrip, fake):
    fake({VIDEO_A: make_player(VIDEO_A, captions=False)}, {})
    result = transkrip.scrape_transcripts(VIDEO_A)
    assert result["error"] == "tanpa_hasil" and result["rows"] == []


def test_empty_caption_body_is_gagal(transkrip, fake):
    fake({VIDEO_A: make_player(VIDEO_A), VIDEO_B: make_player(VIDEO_B)}, {VIDEO_B: MANUAL_TEXT})
    result = transkrip.scrape_transcripts(f"{VIDEO_A}\n{VIDEO_B}")
    assert [video["status"] for video in result["videos"]] == ["gagal", "ok"]
    assert result["error"] is None


def test_stop_keeps_collected_rows(transkrip, fake):
    class Stop:
        flag = False

        def is_set(self):
            return self.flag

    stop = Stop()

    def on_get(url):
        if "timedtext" in url:
            stop.flag = True

    transport = fake({VIDEO_A: make_player(VIDEO_A), VIDEO_B: make_player(VIDEO_B)},
                     {VIDEO_A: MANUAL_TEXT, VIDEO_B: MANUAL_TEXT}, on_get)
    result = transkrip.scrape_transcripts(f"{VIDEO_A}\n{VIDEO_B}", stop_event=stop)
    assert result["stop_reason"] == "dihentikan" and len(result["rows"]) == 3
    assert not any(VIDEO_B in url for url in transport.urls)


def test_invalid_input(transkrip, fake):
    transport = fake({}, {})
    result = transkrip.scrape_transcripts("https://vimeo.com/1")
    assert result["error"] == "invalid_url" and "vimeo" in result["message"]
    assert transport.urls == []


# --------------------------------------------------------------------------- #
# App wiring
# --------------------------------------------------------------------------- #

def test_registered_scraper_is_the_same_module():
    assert callable(sources.load("youtube_transkrip").scrape_transcripts)
    assert sources.FUNCTIONS["youtube_transkrip"] == "scrape_transcripts"


def test_transcript_source_is_family_c():
    from workspace_app import families
    frame = pd.DataFrame({"teks": ["a"], "channel": ["K"], "judul_video": ["J"]})
    assert families.detect({"source": "youtube_transkrip"}, frame)[0] == ["C"]


def test_group_column_falls_back_to_video():
    from workspace_app import news
    one_channel = pd.DataFrame({"channel": ["K", "K"], "judul_video": ["A", "B"]})
    assert news.group_column(one_channel) == "judul_video"
    two = pd.DataFrame({"channel": ["K", "L"], "judul_video": ["A", "B"]})
    assert news.group_column(two) == "channel"
    news_like = pd.DataFrame({"portal": ["x", "y"], "channel": ["K", "L"]})
    assert news.group_column(news_like) == "portal"


def test_catalogue_groups_youtube():
    from workspace_app import studio
    assert studio.GROUPED["youtube_transkrip"] == "youtube" and studio.GROUPED["youtube"] == "youtube"


def test_preprocessing_reads_teks():
    from workspace_app import preprocess
    assert preprocess.TEXT_COLUMNS["youtube_transkrip"] == ["teks"]


def test_execute_passes_options(monkeypatch):
    seen = {}
    module = sources.load("youtube_transkrip")

    def scrape(**options):
        seen.update(options)
        return {"rows": [{"teks": "a"}], "error": None}

    monkeypatch.setattr(module, "scrape_transcripts", scrape)
    rows, _meta, error = sources.execute(
        "youtube_transkrip", {"url_input": VIDEO_A, "language": "id", "max_minutes": 5},
        None, None, lambda *_: None, lambda *_: None)
    assert rows == [{"teks": "a"}] and error is None
    assert seen["language"] == "id" and "user_data_dir" not in seen and seen["real_chrome"] is False


def test_validate_rejects_bad_input():
    from workspace_app import views
    with pytest.raises(ValueError):
        views.validate("youtube_transkrip", {"url_input": "https://vimeo.com/1", "language": "id", "max_minutes": 5})
    with pytest.raises(ValueError, match="bahasa"):
        views.validate("youtube_transkrip", {"url_input": VIDEO_A, "language": "indonesia!", "max_minutes": 5})
    views.validate("youtube_transkrip", {"url_input": VIDEO_A, "language": "pt-BR", "max_minutes": 5})


def test_method_rows_count_videos():
    from workspace_app import views
    job = {"source": "youtube_transkrip", "params": {"url_input": f"{VIDEO_A}\n{VIDEO_B}", "language": "id",
                                                    "max_minutes": 5},
           "started": "2026-12-03T10:00:00+07:00", "status": "done", "count": 6}
    rows = dict(views.method_rows(job))
    assert rows["Video"] == "2 video" and rows["Bahasa caption"] == "id"
