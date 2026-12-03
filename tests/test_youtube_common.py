"""Pins the YouTube watch-page helpers shared by the comment and transcript scrapers (no browser, no network)."""
import importlib.util

import pytest

from workspace_app import sources


@pytest.fixture(scope="module")
def youtube():
    return sources.load("youtube")


@pytest.fixture(scope="module")
def common():
    path = sources.SHARED / "youtube_common.py"
    spec = importlib.util.spec_from_file_location("_test_youtube_common", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_video_id_variants(youtube):
    get = youtube.extract_video_id
    for link in ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=10", "youtu.be/dQw4w9WgXcQ",
                 "https://m.youtube.com/shorts/dQw4w9WgXcQ", "dQw4w9WgXcQ"):
        assert get(link) == "dQw4w9WgXcQ"
    with pytest.raises(ValueError, match="Hanya link YouTube"):
        get("https://vimeo.com/watch?v=dQw4w9WgXcQ")
    with pytest.raises(ValueError, match="ID video tidak valid"):
        get("https://www.youtube.com/@kompastv")


def test_parse_video_reads_player_details(youtube):
    player = {"videoDetails": {"title": "Judul", "author": "Kanal", "channelId": "UC1", "lengthSeconds": "90"}}
    video = youtube._parse_video({}, player, "dQw4w9WgXcQ", "u")
    assert (video["judul"], video["kanal"], video["durasi_detik"]) == ("Judul", "Kanal", 90)


def test_extract_assignment_reads_json(youtube):
    html = 'var ytInitialPlayerResponse = {"a": {"b": 1}};var x = 2;'
    assert youtube._extract_assignment(html, "ytInitialPlayerResponse") == {"a": {"b": 1}}


def test_shared_module_exposes_helpers(common):
    assert common.extract_video_id("youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert common.normalize_youtube_url("dQw4w9WgXcQ")[1] == "dQw4w9WgXcQ"
    assert common.extract_assignment('x = {"k": 1};', "x") == {"k": 1}
    player = {"videoDetails": {"title": "T", "author": "A"}, "playabilityStatus": {"status": "LOGIN_REQUIRED"}}
    assert common.parse_video({}, player, "dQw4w9WgXcQ", "u")["kanal"] == "A"
    assert common.playability_error(player) == "login_required"
