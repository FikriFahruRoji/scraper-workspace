# YouTube Transkrip Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A new source, YouTube Transkrip, that takes several YouTube links and returns one dataset of caption text split into sentence-sized rows with timestamps, detected as analysis family C.

**Architecture:** Watch-page helpers move out of the comment scraper into `scrapers/_shared/youtube_common.py` (the pattern `shopee_common.py` already uses). A new `scrapers/youtube_transkrip/scraper.py` reads `captionTracks` from the watch page's `ytInitialPlayerResponse`, fetches the chosen track as `fmt=json3` through `StealthTransport`, and splits it with pure functions: per sentence for manual captions, per time window for auto captions. The app registers it as its own source, shown in the catalogue as a second member of a "YouTube" row.

**Tech Stack:** Python 3.11, Scrapling via `StealthTransport`, Streamlit, pandas, pytest. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-03-youtube-transkrip-design.md`

## Global Constraints

- No new dependency (no `youtube-transcript-api`, no Whisper, no punctuation model).
- No login, no CAPTCHA bypass, no age-verification bypass. Such videos are skipped with a message.
- The YouTube comment scraper must keep working; the full suite (baseline `315 passed, 1 skipped`) stays green.
- At most 50 videos per job.
- Default caption language `id`; manual before auto.
- Dataset columns, in this order: `video_id`, `judul_video`, `channel`, `tanggal_upload`, `url`, `bahasa`, `jenis_caption`, `urutan`, `mulai_detik`, `selesai_detik`, `teks`.
- `jenis_caption` values: `manual`, `auto`.
- Auto windows: cut at the first pause ≥ 1.5 s once the window is ≥ 15 s long; force a cut at 35 s.
- User-facing messages in Indonesian, wrapped in `tr(...)` in the app.
- Work directly on `main`; one commit per task.
- Run tests with `.venv/bin/python -m pytest -q tests`.

## Review Focus

1. A **manual** track with little or no punctuation would become one huge row. Expected: any sentence longer than 35 s is re-split with the window rule. (Task 2, `test_manual_without_punctuation_falls_back_to_windows`)
2. Caption text with HTML entities (`&#39;`, `&amp;`), line breaks, or noise-only cues like `[Musik]`. Expected: entities unescaped, whitespace collapsed, bracket-only cues dropped. (Task 2, `test_json3_text_is_cleaned`)
3. The same video pasted twice in different forms (`youtu.be/ID` and `watch?v=ID`). Expected: fetched once. (Task 2, `test_parse_videos_dedupes_and_limits`)
4. One video in a batch has no captions, is age-restricted, or returns an empty caption body. Expected: the other videos are still collected, the failure is named in `message`, and the job is not an error unless every video failed. (Task 3, `test_one_failed_video_does_not_fail_the_job`)
5. Stop pressed or time limit hit mid-batch. Expected: rows collected so far are kept and checkpointed, `stop_reason` says why. (Task 3, `test_stop_keeps_collected_rows`)

---

### Task 1: Shared YouTube watch-page module

Pure refactor. Pin behavior first, then move.

**Files:**
- Create: `scrapers/_shared/youtube_common.py`
- Modify: `scrapers/youtube/scraper.py` (remove moved definitions, import them back under the same names)
- Test: `tests/test_youtube_common.py`

**Interfaces:**
- Produces (module `youtube_common`, importable by plain name from any scraper because `sources.load` puts `scrapers/_shared` on `sys.path`):
  `ALLOWED_HOSTS`, `VIDEO_ID_RE`, `WATCH_URL`,
  `clean(text) -> str`, `first_str(*values) -> str`, `parse_count(raw) -> int`,
  `extract_video_id(value: str) -> str` (raises `ValueError`), `normalize_youtube_url(value: str) -> tuple[str, str]`,
  `joined_text(value) -> str`, `extract_assignment(text: str, name: str) -> Any | None`,
  `find_objects(root, key: str) -> list[dict]`, `parse_video(initial, player, video_id: str, url: str) -> dict`,
  `playability_error(player) -> str | None`, `page_text(response) -> str`, `load_watch_page(session, url: str) -> str`.
- `scrapers/youtube/scraper.py` keeps its old private names as aliases (`_clean = clean`, etc., or `from youtube_common import clean as _clean, ...`) so none of its other code changes. Public `extract_video_id` and `normalize_youtube_url` stay importable from it.

- [ ] **Step 1: Write the pinning tests** in `tests/test_youtube_common.py`, loading through `sources.load("youtube")` (as `tests/test_shopee.py` does) so they run against the current code first:

```python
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
```

Plus one test that `youtube_common` itself exposes the same three behaviors (`import youtube_common` after `sources.load("youtube")`, or load it with `importlib` from `scrapers/_shared`).

- [ ] **Step 2: Run**: `.venv/bin/python -m pytest -q tests/test_youtube_common.py`. Expected: the three `youtube` tests PASS, the `youtube_common` test FAILS (module missing).
- [ ] **Step 3: Move the definitions** listed in Interfaces into `scrapers/_shared/youtube_common.py` with public names; import them back into `scrapers/youtube/scraper.py` under the old names. Update the `stealth_transport.py` docstring line if it lists users.
- [ ] **Step 4: Run** the full suite. Expected: all pass (baseline + 4).
- [ ] **Step 5: Commit**: `refactor: share YouTube watch-page helpers in scrapers/_shared/youtube_common.py`

---

### Task 2: Caption parsing and splitting (pure functions)

**Files:**
- Create: `scrapers/youtube_transkrip/scraper.py` (parsing part only in this task)
- Test: `tests/test_youtube_transkrip.py`, fixtures in `tests/fixtures/youtube_transkrip/` (`manual.json3.json`, `auto.json3.json`, `player.json`: small hand-written files in YouTube's real shapes)

**Interfaces:**
- Consumes: `youtube_common.extract_video_id`, `clean`, `joined_text`.
- Produces (in `scrapers/youtube_transkrip/scraper.py`):
  - `MAX_VIDEOS = 50`, `WINDOW_MIN_S = 15.0`, `WINDOW_GAP_S = 1.5`, `WINDOW_MAX_S = 35.0`
  - `Segment = tuple[float, float, str]` meaning `(start_s, end_s, text)`
  - `parse_videos(text: str) -> list[str]`: IDs from links/IDs split on newlines, commas, semicolons or spaces; order kept, duplicates dropped. `ValueError("Masukkan minimal satu link video YouTube.")` when empty; `ValueError` naming the limit when more than 50; the `extract_video_id` error, prefixed with the offending line, when one line is invalid.
  - `caption_tracks(player: dict) -> list[dict]`: from `player["captions"]["playerCaptionsTracklistRenderer"]["captionTracks"]`; each `{"url": baseUrl, "bahasa": languageCode, "nama": joined_text(name), "jenis": "auto" if kind == "asr" else "manual"}`. Empty list when absent.
  - `pick_track(tracks: list[dict], language: str = "id") -> dict | None`: order of preference: manual in `language`, auto in `language`, manual any, auto any. Language match compares the part before `-` case-insensitively (`id` matches `id-ID`).
  - `parse_json3(data: dict) -> list[Segment]`
  - `split_sentences(segments: list[Segment]) -> list[Segment]`
  - `window_segments(segments: list[Segment]) -> list[Segment]`
  - `split_track(segments: list[Segment], jenis: str) -> list[Segment]`: `manual` → `split_sentences`, then any piece longer than `WINDOW_MAX_S` is re-split by `window_segments` on the segments it covers; `auto` → `window_segments`.

- [ ] **Step 1: Write failing tests**:

```python
def test_parse_videos_dedupes_and_limits(transkrip):
    text = "https://youtu.be/dQw4w9WgXcQ\nhttps://www.youtube.com/watch?v=dQw4w9WgXcQ, 9bZkp7q19f0"
    assert transkrip.parse_videos(text) == ["dQw4w9WgXcQ", "9bZkp7q19f0"]
    with pytest.raises(ValueError, match="minimal satu"):
        transkrip.parse_videos(" \n ,")
    with pytest.raises(ValueError, match="50"):
        transkrip.parse_videos("\n".join(f"{i:011d}".replace("0", "a") for i in range(51)))  # 51 distinct valid IDs

def test_pick_track_prefers_manual_then_language(transkrip):
    tracks = [{"bahasa": "en", "jenis": "manual"}, {"bahasa": "id", "jenis": "auto"}, {"bahasa": "id-ID", "jenis": "manual"}]
    assert transkrip.pick_track(tracks, "id") == {"bahasa": "id-ID", "jenis": "manual"}
    assert transkrip.pick_track(tracks[:2], "id")["jenis"] == "auto"
    assert transkrip.pick_track(tracks[:1], "id")["bahasa"] == "en"
    assert transkrip.pick_track([], "id") is None

def test_caption_tracks_from_player(transkrip, player_fixture):
    tracks = transkrip.caption_tracks(player_fixture)
    assert [t["jenis"] for t in tracks] == ["manual", "auto"] and tracks[0]["url"].startswith("https://")
    assert transkrip.caption_tracks({}) == []

def test_json3_text_is_cleaned(transkrip):
    data = {"events": [{"tStartMs": 0, "dDurationMs": 2000, "segs": [{"utf8": "it&#39;s  ok\n&amp; jalan"}]},
                       {"tStartMs": 2000, "dDurationMs": 1000, "segs": [{"utf8": "[Musik]"}]},
                       {"tStartMs": 3000, "dDurationMs": 1000, "aAppend": 1, "segs": [{"utf8": "\n"}]}]}
    assert transkrip.parse_json3(data) == [(0.0, 2.0, "it's ok & jalan")]

def test_manual_split_by_sentence(transkrip, manual_fixture):
    pieces = transkrip.split_track(transkrip.parse_json3(manual_fixture), "manual")
    # fixture: "Halo semua. Hari ini kita bahas" (0–4 s) + "harga beras. Apakah naik?" (4–8 s)
    assert [p[2] for p in pieces] == ["Halo semua.", "Hari ini kita bahas harga beras.", "Apakah naik?"]
    assert pieces[1][:2] == (0.0, 8.0)  # spans both cues

def test_abbreviation_does_not_split(transkrip):
    segs = [(0.0, 3.0, "Kata dr. Budi, harga naik 2.5 persen. Lalu turun.")]
    assert [p[2] for p in transkrip.split_sentences(segs)] == ["Kata dr. Budi, harga naik 2.5 persen.", "Lalu turun."]

def test_auto_windows_cut_at_pause(transkrip):
    segs = [(float(t), t + 0.9, "kata") for t in range(0, 16)] + [(18.0, 19.0, "lanjut")]  # pause 15.9→18.0
    pieces = transkrip.window_segments(segs)
    assert [(p[0], p[1]) for p in pieces] == [(0.0, 15.9), (18.0, 19.0)]

def test_auto_windows_force_cut(transkrip):
    segs = [(t * 0.5, t * 0.5 + 0.5, "x") for t in range(100)]  # 50 s, no pause
    assert all(p[1] - p[0] <= 35.0 for p in transkrip.window_segments(segs))

def test_manual_without_punctuation_falls_back_to_windows(transkrip):
    segs = [(t * 2.0, t * 2.0 + 2.0, "tanpa titik") for t in range(40)]  # 80 s, one "sentence"
    pieces = transkrip.split_track(segs, "manual")
    assert len(pieces) > 1 and all(p[1] - p[0] <= 35.0 for p in pieces)
```

Fixtures `transkrip`, `player_fixture`, `manual_fixture` live in the test file (`sources.load("youtube_transkrip")` and `json.loads` of the fixture files). `sources.load` needs `"youtube_transkrip"` in `sources.LABELS`/`FOLDERS`; add just `LABELS["youtube_transkrip"] = "YouTube Transkrip"` here (Task 4 does the rest of the wiring).

- [ ] **Step 2: Run** `.venv/bin/python -m pytest -q tests/test_youtube_transkrip.py`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** the Interfaces above. Notes that the tests don't fully determine:
  - `parse_json3`: skip events without `segs` and `aAppend` events; text = `html.unescape` of joined `utf8`, whitespace collapsed; drop cues whose text is only bracketed tags (`^\[[^\]]*\]$` after cleaning). `start = tStartMs/1000`. `end`: for a cue with several `segs` (auto word timing) use `start + last tOffsetMs/1000 + 0.5`, else `start + dDurationMs/1000`; then clip to the next kept cue's start.
  - `split_sentences`: join cue texts with single spaces while recording each cue's character span; split at `.`, `?`, `!`, `…` followed by whitespace, except after a word in `{"dr", "dll", "dsb", "dst", "no", "hlm", "prof", "ir", "st", "jl", "bpk", "sdr", "mr", "mrs"}` (case-insensitive); a sentence's start/end are the start of its first cue and end of its last overlapping cue.
  - `window_segments` algorithm:

```python
pieces, current = [], []
for index, seg in enumerate(segments):
    current.append(seg)
    length = current[-1][1] - current[0][0]
    nxt = segments[index + 1] if index + 1 < len(segments) else None
    pause = (nxt[0] - seg[1]) if nxt else None
    if nxt is None or length >= WINDOW_MAX_S or (length >= WINDOW_MIN_S and pause >= WINDOW_GAP_S) \
            or (nxt[1] - current[0][0] > WINDOW_MAX_S):
        pieces.append((current[0][0], current[-1][1], " ".join(s[2] for s in current)))
        current = []
```

- [ ] **Step 4: Run** the test file, then the full suite. Expected: all pass.
- [ ] **Step 5: Commit**: `feat(youtube_transkrip): parse and split YouTube captions`

---

### Task 3: `scrape_transcripts` orchestration

**Files:**
- Modify: `scrapers/youtube_transkrip/scraper.py`
- Test: `tests/test_youtube_transkrip.py`

**Interfaces:**
- Consumes: Task 1 `load_watch_page`, `extract_assignment`, `parse_video`, `playability_error`, `WATCH_URL`; Task 2 functions; `stealth_transport.StealthTransport`.
- Produces:

```python
def scrape_transcripts(url_input: str, *, language: str = "id", max_minutes: int = 10,
                       headless: bool = True, real_chrome: bool = True,
                       log_cb=None, stop_event=None, checkpoint_cb=None, **_ignored) -> dict
```

  Returns `{"rows": list[dict], "videos": list[dict], "stop_reason": str, "error": str | None, "message": str, "diambil_pada": iso}`.
  - `rows`: dicts with exactly the Global Constraints columns. `judul_video` = `parse_video(...)["judul"]`, `channel` = `["kanal"]`, `tanggal_upload` = first 10 chars of `player["microformat"]["playerMicroformatRenderer"]["publishDate"]` (or `uploadDate`), `""` if absent; `url` = `https://www.youtube.com/watch?v=<id>&t=<int mulai_detik>s`; `urutan` from 1 per video; `mulai_detik`/`selesai_detik` rounded to 0.1.
  - `videos`: one entry per input video: `{"video_id", "judul_video", "status": "ok" | "tanpa_caption" | "perlu_login" | "tidak_tersedia" | "gagal", "jenis_caption", "bahasa", "baris"}`.
  - `stop_reason`: `"selesai"`, `"dihentikan"` (stop_event set), or `"waktu"` (max_minutes reached; `0` means the 30-minute hard cap). `"waktu"` is in `sources.execute`'s error set, so a timed-out job shows as partial with its message, which is intended.
  - `error`: `"invalid_url"` when `parse_videos` raises (message = its text); `"tanpa_hasil"` when no video produced rows (message lists each video's status); else `None`.
  - `message`: e.g. `"3 dari 4 video berhasil (412 baris). Gagal: abc123 (tanpa caption)."`

- [ ] **Step 1: Write failing tests** with a fake transport. Monkeypatch the module's `StealthTransport` with a context-manager class whose `get(url, timeout=...)` returns an object with `status=200` and `text`/`html_content`: watch URLs return an HTML string containing `ytInitialPlayerResponse = <player json>;`, caption URLs (containing `fmt=json3`) return the json3 fixture text. Tests:
  - `test_collects_rows_for_each_video`: two video IDs, both with manual tracks → rows have the exact column list in order, `urutan` restarts at 1 for the second video, `tanggal_upload == "2026-11-30"`, `url` ends with `&t=4s` for a row starting at 4.0 s, `error is None`, `checkpoint_cb` was called.
  - `test_caption_url_requests_json3`: the fetched caption URL contains `fmt=json3` and `tlang` is absent.
  - `test_one_failed_video_does_not_fail_the_job`: three IDs, one player has no `captions`, one has `playabilityStatus.status == "LOGIN_REQUIRED"` → rows only from the third, `error is None`, statuses `tanpa_caption` and `perlu_login`, both IDs appear in `message`.
  - `test_all_failed_is_an_error`: every player without captions → `error == "tanpa_hasil"`, `rows == []`.
  - `test_empty_caption_body_is_gagal`: caption fetch returns `""` → that video `status == "gagal"`.
  - `test_stop_keeps_collected_rows`: `stop_event` whose `is_set()` turns true after the first video's caption fetch → rows of video 1 kept, `stop_reason == "dihentikan"`, video 2 not fetched.
  - `test_invalid_input`: `url_input="https://vimeo.com/1"` → `error == "invalid_url"`, no transport opened.
- [ ] **Step 2: Run** the test file. Expected: new tests FAIL (`scrape_transcripts` missing).
- [ ] **Step 3: Implement** `scrape_transcripts`. One `StealthTransport(headless=headless, real_chrome=real_chrome, timeout=30)` for the whole batch; per video: watch page → player → playability → tracks → `pick_track` → `session.get(track["url"] + "&fmt=json3")` → `parse_json3(json.loads(text))` → `split_track` → rows; `checkpoint_cb(all_rows)` after each video; check stop and elapsed time before each video; per-video exceptions become `status="gagal"` with a log line, never abort the batch. Log lines in Indonesian with the same emoji style as `scrapers/youtube/scraper.py`. Module docstring states the same public-data and Terms-of-Service notes as the comment scraper.
- [ ] **Step 4: Run** the test file, then the full suite. Expected: all pass.
- [ ] **Step 5: Commit**: `feat(youtube_transkrip): collect transcripts for many videos`

---

### Task 4: App wiring

**Files:**
- Modify: `workspace_app/sources.py` (`FUNCTIONS["youtube_transkrip"] = "scrape_transcripts"`)
- Modify: `workspace_app/studio.py` (`CATALOG` entry `(":material/subtitles:", "Media Sosial", "Ambil transkrip (caption) dari banyak video YouTube, dipecah per kalimat dengan waktu mulai")`; new `GROUPS["youtube"] = ("YouTube", ("youtube", "youtube_transkrip"), "Kumpulkan komentar dan balasan, atau transkrip caption, dari video YouTube")`)
- Modify: `workspace_app/views.py` (`params_for`, `validate`, `method_rows`)
- Modify: `workspace_app/families.py` (`SOURCE_FAMILIES["youtube_transkrip"] = ("C",)`)
- Modify: `workspace_app/preprocess.py` (`TEXT_COLUMNS["youtube_transkrip"] = ["teks"]`)
- Modify: `workspace_app/news.py` (`GROUP_COLUMNS = ("portal", "sumber_data", "channel", "judul_video")`)
- Modify: `workspace_app/ui.py` (`BRAND_COLORS["youtube_transkrip"] = "#FF0000"`; `source_chip` shared map `"youtube_transkrip": "youtube"`)
- Modify: `README.md` (source count badge/text and the sources table row for YouTube Transkrip; count = `len(sources.LABELS)`)
- Test: `tests/test_youtube_transkrip.py` (app part)

**Interfaces:**
- Consumes: Task 3 `scrape_transcripts`, Task 2 `parse_videos`.
- Form returns `dict(url_input=<text_area>, language=<text, default "id">, max_minutes=time_limit(source))`. Text area modeled on the `tokopedia_ulasan` one: label `tr("Link atau ID video YouTube")`, help `tr("Satu link per baris, maksimal 50 video.")`; language help `tr("Kode bahasa caption, misalnya id atau en. Kalau tidak tersedia, caption lain yang ada akan dipakai.")`; caption line `tr("Caption manual dipecah per kalimat; caption otomatis dipecah per jeda bicara (sekitar 15–35 detik).")`.
- `validate`: `item_keys["youtube_transkrip"] = ["url_input"]`; then `load(source).parse_videos(params["url_input"])`; language must match `^[A-Za-z]{2,3}(-[A-Za-z]{2,4})?$`, else `ValueError(tr("Kode bahasa caption tidak dikenali."))`.
- `method_rows`: exclude `youtube_transkrip` from the generic `url_input` row (like the Shopee/Tokopedia exclusion) and add `("Video", tr("{0} video", n))` and `("Bahasa caption", language)`.

- [ ] **Step 1: Write failing tests**:

```python
def test_transcript_source_is_family_c():
    frame = pd.DataFrame({"teks": ["a"], "channel": ["K"], "judul_video": ["J"]})
    assert families.detect({"source": "youtube_transkrip"}, frame)[0] == ["C"]

def test_group_column_falls_back_to_video():
    one_channel = pd.DataFrame({"channel": ["K", "K"], "judul_video": ["A", "B"]})
    assert news.group_column(one_channel) == "judul_video"
    two = pd.DataFrame({"channel": ["K", "L"], "judul_video": ["A", "B"]})
    assert news.group_column(two) == "channel"
    news_like = pd.DataFrame({"portal": ["x", "y"], "channel": ["K", "L"]})
    assert news.group_column(news_like) == "portal"

def test_catalogue_groups_youtube():
    assert studio.GROUPED["youtube_transkrip"] == "youtube" and studio.GROUPED["youtube"] == "youtube"

def test_execute_passes_options(monkeypatch):
    seen = {}
    module = sources.load("youtube_transkrip")
    monkeypatch.setattr(module, "scrape_transcripts", lambda **kw: seen.update(kw) or {"rows": [{"teks": "a"}], "error": None})
    rows, meta, error = sources.execute("youtube_transkrip", {"url_input": "dQw4w9WgXcQ", "language": "id", "max_minutes": 5},
                                        None, None, lambda *_: None, lambda *_: None)
    assert rows == [{"teks": "a"}] and error is None
    assert seen["language"] == "id" and "user_data_dir" not in seen and seen["real_chrome"] is False

def test_validate_rejects_bad_input():
    with pytest.raises(ValueError):
        views.validate("youtube_transkrip", {"url_input": "https://vimeo.com/1", "language": "id", "max_minutes": 5})
    with pytest.raises(ValueError, match="bahasa"):
        views.validate("youtube_transkrip", {"url_input": "dQw4w9WgXcQ", "language": "indonesia!", "max_minutes": 5})
```

Check how `tests/test_workspace.py` imports `views`/`studio` and reuse that; if a test there asserts the catalogue row list or source count, update the expected value in the same commit.
- [ ] **Step 2: Run** the test file. Expected: new tests FAIL.
- [ ] **Step 3: Implement** the wiring listed under Files and Interfaces.
- [ ] **Step 4: Run** the full suite. Expected: all pass.
- [ ] **Step 5: Commit**: `feat: register YouTube Transkrip source (family C, grouped with YouTube)`

---

### Task 5: Live check

No code unless it finds a bug (then: failing test first, fix, commit).

- [ ] **Step 1:** Run the scraper directly on two public videos, one with manual Indonesian captions and one with auto captions only:

```bash
.venv/bin/python -c "from workspace_app import sources; r = sources.load('youtube_transkrip').scrape_transcripts('<link1>\n<link2>', log_cb=print, real_chrome=False); print(r['message']); print(r['rows'][:3])"
```

Expected: both videos `ok`, manual rows end in sentence punctuation, auto rows 15–35 s long. If YouTube returns an empty caption body, try the fallback in the spec (fetch through the browser page) before reporting.
- [ ] **Step 2:** Start the app, open Lakukan Scraping → YouTube, switch to Transkrip, run the same two links, then open Rekomendasi Analisis on the result. Expected: family C recommendations; "Kata pembeda antarportal" runnable with groups by video.
- [ ] **Step 3:** Commit any fix.
