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


def test_caption_tracks_from_player(transkrip, player_fixture):
    tracks = transkrip.caption_tracks(player_fixture)
    assert [t["jenis"] for t in tracks] == ["manual", "auto"]
    assert tracks[1]["nama"] == "Indonesia (dibuat otomatis)" and tracks[0]["bahasa"] == "id"
    assert transkrip.caption_tracks({}) == []


def test_default_track_follows_player(transkrip, player_fixture):
    renderer = player_fixture["captions"]["playerCaptionsTracklistRenderer"]
    renderer["audioTracks"] = [{"defaultCaptionTrackIndex": 1}]
    renderer["defaultAudioTrackIndex"] = 0
    assert transkrip.default_track(player_fixture)["jenis"] == "auto"
    del renderer["audioTracks"]
    assert transkrip.default_track(player_fixture)["jenis"] == "manual"
    assert transkrip.default_track({}) is None


# --------------------------------------------------------------------------- #
# Panel rows
# --------------------------------------------------------------------------- #

def test_parse_timestamp_reads_local_and_colon_formats(transkrip):
    assert transkrip.parse_timestamp("0.18") == 18.0
    assert transkrip.parse_timestamp("30.26") == 1826.0
    assert transkrip.parse_timestamp("1.02.03") == 3723.0
    assert transkrip.parse_timestamp(" 1:02 ") == 62.0
    with pytest.raises(ValueError):
        transkrip.parse_timestamp("kemarin")


def test_panel_segments_clean_and_time(transkrip):
    items = [{"waktu": "0.00", "teks": "[Musik]"}, {"waktu": "0.02", "teks": "Halo  semua.\nHari ini"},
             {"waktu": "rusak", "teks": "dibuang"}, {"waktu": "0.09", "teks": "kita bahas beras."}]
    assert transkrip.panel_segments(items, length_s=15) == [(2.0, 9.0, "Halo semua. Hari ini"),
                                                            (9.0, 14.0, "kita bahas beras.")]


def test_noise_row_ends_the_row_before_it(transkrip):
    items = [{"waktu": "0.00", "teks": "Halo."}, {"waktu": "0.05", "teks": "[Musik]"},
             {"waktu": "1.35", "teks": "Lanjut."}]
    assert transkrip.panel_segments(items, length_s=300) == [(0.0, 5.0, "Halo."), (95.0, 100.0, "Lanjut.")]


def test_last_row_is_not_stretched_to_the_outro(transkrip):
    assert transkrip.panel_segments([{"waktu": "0.10", "teks": "akhir."}], length_s=600) == [(10.0, 15.0, "akhir.")]
    assert transkrip.panel_segments([{"waktu": "0.10", "teks": "akhir."}], length_s=12) == [(10.0, 12.0, "akhir.")]


def test_music_break_acts_as_a_pause_for_unpunctuated_text(transkrip):
    items = ([{"waktu": f"0.{t:02d}", "teks": "kata kata"} for t in range(0, 20, 2)]
             + [{"waktu": "0.20", "teks": "[Musik]"}]
             + [{"waktu": f"0.{t:02d}", "teks": "lagi lagi"} for t in range(30, 42, 2)])
    pieces = transkrip.split_track(transkrip.panel_segments(items, length_s=60))
    assert [(p[0], p[1]) for p in pieces] == [(0.0, 20.0), (30.0, 45.0)]


def test_panel_last_row_without_length(transkrip):
    assert transkrip.panel_segments([{"waktu": "0.04", "teks": "akhir."}]) == [(4.0, 9.0, "akhir.")]


# --------------------------------------------------------------------------- #
# Splitting
# --------------------------------------------------------------------------- #

def test_split_by_sentence_across_rows(transkrip):
    segs = [(0.0, 4.0, "Halo semua. Hari ini kita bahas"), (4.0, 8.0, "harga beras. Apakah naik?")]
    pieces = transkrip.split_track(segs)
    assert [p[2] for p in pieces] == ["Halo semua.", "Hari ini kita bahas harga beras.", "Apakah naik?"]
    assert [p[:2] for p in pieces] == [(0.0, 4.0), (0.0, 8.0), (4.0, 8.0)]


def test_abbreviation_does_not_split(transkrip):
    segs = [(0.0, 3.0, "Kata dr. Budi, harga naik 2.5 persen. Lalu turun.")]
    assert [p[2] for p in transkrip.split_sentences(segs)] == ["Kata dr. Budi, harga naik 2.5 persen.", "Lalu turun."]


def test_windows_cut_at_pause(transkrip):
    segs = [(float(t), t + 0.9, "kata") for t in range(0, 16)] + [(18.0, 19.0, "lanjut")]
    pieces = transkrip.window_segments(segs)
    assert [(p[0], p[1]) for p in pieces] == [(0.0, 15.9), (18.0, 19.0)]


def test_windows_force_cut(transkrip):
    segs = [(t * 0.5, t * 0.5 + 0.5, "x") for t in range(100)]
    pieces = transkrip.window_segments(segs)
    assert len(pieces) > 1 and all(p[1] - p[0] <= 35.0 for p in pieces)
    assert sum(len(p[2].split()) for p in pieces) == 100


def test_text_without_punctuation_falls_back_to_windows(transkrip):
    segs = [(t * 2.0, t * 2.0 + 2.0, "tanpa titik") for t in range(40)]
    pieces = transkrip.split_track(segs)
    assert len(pieces) > 1 and all(p[1] - p[0] <= 35.0 for p in pieces)
    assert sum(len(p[2].split()) for p in pieces) == 80


def test_long_sentence_does_not_repeat_neighbours(transkrip):
    segs = ([(0.0, 2.0, "Awal. tanpa")] + [(2.0 + 2 * i, 4.0 + 2 * i, "titik") for i in range(20)]
            + [(42.0, 44.0, "akhir. Berikut.")])
    pieces = transkrip.split_track(segs)
    words = " ".join(p[2] for p in pieces).split()
    assert words == "Awal. tanpa".split() + ["titik"] * 20 + "akhir. Berikut.".split()
    assert pieces[0][2] == "Awal." and pieces[-1][2] == "Berikut."


# --------------------------------------------------------------------------- #
# scrape_transcripts with a fake browser
# --------------------------------------------------------------------------- #

VIDEO_A, VIDEO_B, VIDEO_C = "dQw4w9WgXcQ", "9bZkp7q19f0", "kJQP7kiw5Fk"
PANEL = [{"waktu": "0.00", "teks": "Halo semua. Hari ini kita bahas"}, {"waktu": "0.04", "teks": "harga beras. Apakah naik?"}]


def make_player(video_id, captions=True, status="OK", length=8):
    player = fixture("player.json")
    player["playabilityStatus"]["status"] = status
    player["videoDetails"].update(videoId=video_id, title=f"Video {video_id}", lengthSeconds=str(length))
    if not captions:
        del player["captions"]
    return player


class FakePage:
    def __init__(self, module, player, items, click):
        self.module, self.player, self.items, self.click = module, player, items, click
        self.evaluated = []

    def content(self):
        return "<html><script>var ytInitialPlayerResponse = " + json.dumps(self.player) + ";</script></html>"

    def evaluate(self, script, *args):
        self.evaluated.append(script)
        if script is self.module._CLICK_JS:
            if isinstance(self.click, list):  # successive answers while the page is still rendering
                return self.click.pop(0) if len(self.click) > 1 else self.click[0]
            return self.click
        if script is self.module._ITEMS_JS:
            return self.items
        raise AssertionError("unexpected script")

    def wait_for_timeout(self, _ms):
        pass


class FakeSession:
    """Serves each video's page from `videos`: {id: (player, items, click result) or Exception}."""

    def __init__(self, module, videos, on_fetch=None):
        self.module, self.videos, self.on_fetch, self.urls, self.pages = module, videos, on_fetch, [], []

    def __call__(self, **_options):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def fetch(self, url, page_action=None, **_options):
        self.urls.append(url)
        video = self.videos[url.split("v=")[1][:11]]
        if isinstance(video, Exception):
            raise video
        page = FakePage(self.module, *video)
        self.pages.append(page)
        page_action(page)
        if self.on_fetch:
            self.on_fetch(url)


@pytest.fixture
def fake(transkrip, monkeypatch):
    def install(videos, on_fetch=None):
        session = FakeSession(transkrip, videos, on_fetch)
        monkeypatch.setattr(transkrip, "StealthySession", session)
        return session
    return install


COLUMNS = ["video_id", "judul_video", "channel", "tanggal_upload", "url", "bahasa", "jenis_caption",
           "urutan", "mulai_detik", "selesai_detik", "teks"]


def test_collects_rows_for_each_video(transkrip, fake):
    fake({VIDEO_A: (make_player(VIDEO_A), PANEL, "clicked"), VIDEO_B: (make_player(VIDEO_B), PANEL, "clicked")})
    saved = []
    result = transkrip.scrape_transcripts(f"{VIDEO_A}\n{VIDEO_B}", checkpoint_cb=saved.append)
    rows = result["rows"]
    assert result["error"] is None and result["stop_reason"] == "selesai"
    assert all(list(row) == COLUMNS for row in rows)
    assert [row["urutan"] for row in rows] == [1, 2, 3, 1, 2, 3]
    assert rows[0]["tanggal_upload"] == "2026-11-30" and rows[0]["channel"] == "Kanal Berita"
    assert rows[0]["judul_video"] == f"Video {VIDEO_A}"
    assert rows[0]["jenis_caption"] == "manual" and rows[0]["bahasa"] == "id"
    assert rows[2]["url"] == f"https://www.youtube.com/watch?v={VIDEO_A}&t=4s"
    assert (rows[2]["mulai_detik"], rows[2]["selesai_detik"], rows[2]["teks"]) == (4.0, 8.0, "Apakah naik?")
    assert saved and len(saved[-1]) == 6
    assert [video["status"] for video in result["videos"]] == ["ok", "ok"]


def test_one_failed_video_does_not_fail_the_job(transkrip, fake):
    fake({VIDEO_A: (make_player(VIDEO_A, captions=False), [], "clicked"),
          VIDEO_B: (make_player(VIDEO_B, status="LOGIN_REQUIRED"), [], "clicked"),
          VIDEO_C: (make_player(VIDEO_C), PANEL, "clicked")})
    result = transkrip.scrape_transcripts(f"{VIDEO_A} {VIDEO_B} {VIDEO_C}")
    assert result["error"] is None
    assert {row["video_id"] for row in result["rows"]} == {VIDEO_C}
    assert [video["status"] for video in result["videos"]] == ["tanpa_caption", "perlu_login", "ok"]
    assert VIDEO_A in result["message"] and VIDEO_B in result["message"]


def test_video_without_captions_is_not_clicked(transkrip, fake):
    session = fake({VIDEO_A: (make_player(VIDEO_A, captions=False), [], "clicked")})
    transkrip.scrape_transcripts(VIDEO_A)
    assert transkrip._CLICK_JS not in session.pages[0].evaluated


def test_all_failed_is_an_error(transkrip, fake):
    fake({VIDEO_A: (make_player(VIDEO_A, captions=False), [], "clicked")})
    result = transkrip.scrape_transcripts(VIDEO_A)
    assert result["rows"] == [] and result["error"] == result["message"]
    assert VIDEO_A in result["error"] and "tanpa caption" in result["error"]


def test_missing_button_or_empty_panel_is_gagal(transkrip, fake):
    fake({VIDEO_A: (make_player(VIDEO_A), PANEL, "no button"), VIDEO_B: (make_player(VIDEO_B), [], "clicked"),
          VIDEO_C: (make_player(VIDEO_C), PANEL, "clicked")})
    result = transkrip.scrape_transcripts(f"{VIDEO_A}\n{VIDEO_B}\n{VIDEO_C}")
    assert [video["status"] for video in result["videos"]] == ["gagal", "gagal", "ok"]
    assert result["error"] is None


def test_click_is_retried_while_page_renders(transkrip, fake):
    fake({VIDEO_A: (make_player(VIDEO_A), PANEL, ["no button", "no button", "clicked"])})
    result = transkrip.scrape_transcripts(VIDEO_A)
    assert [video["status"] for video in result["videos"]] == ["ok"] and len(result["rows"]) == 3


def test_browser_error_on_one_video_continues(transkrip, fake):
    fake({VIDEO_A: RuntimeError("Timeout 30000ms exceeded"), VIDEO_B: (make_player(VIDEO_B), PANEL, "clicked")})
    result = transkrip.scrape_transcripts(f"{VIDEO_A}\n{VIDEO_B}")
    assert [video["status"] for video in result["videos"]] == ["gagal", "ok"] and len(result["rows"]) == 3


def test_stop_keeps_collected_rows(transkrip, fake):
    class Stop:
        flag = False

        def is_set(self):
            return self.flag

    stop = Stop()
    session = fake({VIDEO_A: (make_player(VIDEO_A), PANEL, "clicked"), VIDEO_B: (make_player(VIDEO_B), PANEL, "clicked")},
                   on_fetch=lambda _url: setattr(stop, "flag", True))
    result = transkrip.scrape_transcripts(f"{VIDEO_A}\n{VIDEO_B}", stop_event=stop)
    assert result["stop_reason"] == "dihentikan" and len(result["rows"]) == 3
    assert not any(VIDEO_B in url for url in session.urls)


def test_invalid_input(transkrip, fake):
    session = fake({})
    result = transkrip.scrape_transcripts("https://vimeo.com/1")
    assert result["error"] == "invalid_url" and "vimeo" in result["message"]
    assert session.urls == []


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
        "youtube_transkrip", {"url_input": VIDEO_A, "max_minutes": 5},
        None, None, lambda *_: None, lambda *_: None)
    assert rows == [{"teks": "a"}] and error is None
    assert seen["url_input"] == VIDEO_A and "user_data_dir" not in seen and seen["real_chrome"] is False


def test_validate_rejects_bad_input():
    from workspace_app import views
    with pytest.raises(ValueError):
        views.validate("youtube_transkrip", {"url_input": "https://vimeo.com/1", "max_minutes": 5})
    with pytest.raises(ValueError, match="Isi input"):
        views.validate("youtube_transkrip", {"url_input": "  ", "max_minutes": 5})
    views.validate("youtube_transkrip", {"url_input": VIDEO_A, "max_minutes": 5})


def test_method_rows_count_videos():
    from workspace_app import views
    job = {"source": "youtube_transkrip", "params": {"url_input": f"{VIDEO_A}\n{VIDEO_B}", "max_minutes": 5},
           "started": "2026-12-03T10:00:00+07:00", "status": "done", "count": 6}
    rows = dict(views.method_rows(job))
    assert rows["Video"] == "2 video" and "Bahasa caption" not in rows
