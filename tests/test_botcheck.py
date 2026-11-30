from workspace_app import botcheck as bc


def run(rows, key="ulasan"):
    return bc.score_rows(rows, [str(r.get(key, "")) for r in rows])


def test_copy_paste_across_accounts_scores_half():
    text = "aplikasi ini sangat membantu sekali untuk belanja harian"
    rows = [{"username": "a", "ulasan": text}, {"username": "b", "ulasan": text + "!"},
            {"username": "c", "ulasan": "jelek lambat terus error waktu bayar"}]
    scores, reasons, _ = run(rows)
    assert scores == [0.5, 0.5, 0.0] and reasons[0] == "teks berulang lintas akun"


def test_same_account_repeating_itself_is_not_cross_account():
    text = "aplikasi ini sangat membantu sekali untuk belanja harian"
    scores, _, _ = run([{"username": "a", "ulasan": text}, {"username": "a", "ulasan": text}])
    assert scores == [0.0, 0.0]


def test_without_account_column_three_copies_are_needed():
    text = "aplikasi ini sangat membantu sekali untuk belanja harian"
    assert run([{"ulasan": text}] * 2)[0] == [0.0, 0.0]
    assert run([{"ulasan": text}] * 3)[0] == [0.5] * 3


def test_spam_phone_link_and_keywords():
    rows = [{"ulasan": "hubungi 0812-3456-7890 ya"}, {"ulasan": "mampir www.contoh.com"},
            {"ulasan": "Slot GACOR hari ini"}, {"ulasan": "pengiriman cepat, barang sesuai"}]
    assert run(rows)[0] == [0.4, 0.4, 0.4, 0.0]


def test_text_without_letters():
    assert run([{"ulasan": "👍👍👍 !!!"}, {"ulasan": "12345"}, {"ulasan": "ok"}])[0] == [0.2, 0.2, 0.0]


def test_burst_needs_five_in_ten_minutes():
    base = [{"username": "x", "tanggal": f"2026-11-01 10:0{m}:00", "ulasan": f"komentar nomor {m} beda"}
            for m in range(5)]
    assert run(base)[0] == [0.3] * 5
    spread = [{**r, "tanggal": f"2026-11-01 1{i}:00:00"} for i, r in enumerate(base)]
    assert run(spread)[0] == [0.0] * 5


def test_anonymous_accounts_are_not_one_burst():
    rows = [{"nama": name, "tanggal": f"2026-11-01 10:0{m}:00", "ulasan": f"barang bagus nomor {m}"}
            for m, name in enumerate(["Pembeli", "Pembeli", "j*****n", "j*****n", "Pembeli"])]
    assert run(rows)[0] == [0.0] * 5


def _burst_rows(dates):
    return [{"username": "x", "tanggal": t, "ulasan": f"komentar {i} beda isi"} for i, t in enumerate(dates)]


def test_burst_ignores_rows_without_a_date():
    spread = [f"2026-11-01 {hour:02d}:00" for hour in range(12, 22)]
    window = ["2026-11-01 10:00", "", "2026-11-01 10:02", "bukan tanggal", "2026-11-01 10:04",
              "2026-11-01 10:06", "2026-11-01 10:08"]
    scores, _, _ = run(_burst_rows(window + spread))
    assert scores == [0.3, 0.0, 0.3, 0.0, 0.3, 0.3, 0.3] + [0.0] * 10
    short = ["2026-11-01 10:00", "", "2026-11-01 10:02", "bukan tanggal", "2026-11-01 10:04", "2026-11-01 10:06"]
    assert run(_burst_rows(short + spread))[0] == [0.0] * 16


def test_all_anonymous_accounts_use_the_three_copies_rule():
    text = "aplikasi ini sangat membantu sekali untuk belanja harian"
    assert run([{"nama": "Pembeli", "ulasan": text}] * 3)[0] == [0.5] * 3
    assert run([{"nama": "Pembeli", "ulasan": text}] * 2)[0] == [0.0] * 2


def test_empty_spam_phrase_list_flags_nothing(tmp_path, monkeypatch):
    empty = tmp_path / "kosong.txt"
    empty.write_text("# tidak ada frasa\n\n", encoding="utf-8")
    monkeypatch.setattr(bc, "SPAM_FILE", empty)
    bc.spam_pattern.cache_clear()
    try:
        assert run([{"ulasan": "pengiriman cepat, barang sesuai"}, {"ulasan": "slot gacor"}])[0] == [0.0, 0.0]
    finally:
        bc.spam_pattern.cache_clear()


def test_signals_add_up_and_skipped_signals_are_reported():
    text = "promo gacor cek bio sekarang juga ya kak"
    scores, reasons, skipped = run([{"ulasan": text}] * 3)
    assert scores == [0.9] * 3 and reasons[0] == "teks berulang lintas akun; pola spam/promo"
    assert any(note.startswith("posting beruntun") for note in skipped)
    assert bc.score_rows([], []) == ([], [], [])


def test_short_stock_phrases_are_not_repeats():
    assert run([{"username": "a", "ulasan": "barang sesuai pesanan"},
                {"username": "b", "ulasan": "barang sesuai pesanan"}])[0] == [0.0, 0.0]
    assert run([{"username": "a", "ulasan": "aplikasi sangat membantu"},
                {"username": "b", "ulasan": "aplikasi sangat membantu 👍"}])[0] == [0.0, 0.0]


def test_phone_pattern_ignores_hours_and_dates():
    rows = [{"ulasan": "buka jam 08.00 - 17.00"}, {"ulasan": "jam 08.00-21.00"},
            {"ulasan": "pesan tanggal 08-10-2024"}, {"ulasan": "pesan 08-10-2024 10 pcs"},
            {"ulasan": "order 08-10-2024 12 barang"}, {"ulasan": "datang 08 10 2024 jam 10"}]
    assert run(rows)[0] == [0.0] * 6
    rows = [{"ulasan": "hubungi 0812-3456-7890 ya"}, {"ulasan": "wa 081234567890"}, {"ulasan": "hubungi +62 812 3456 7890"},
            {"ulasan": "wa 0812 3456 7890 10 pcs ready"}]
    assert run(rows)[0] == [0.4] * 4


def test_ambiguous_single_words_are_not_spam():
    assert run([{"ulasan": "slot kartu SD rusak"}, {"ulasan": "dapat diskon besar"}])[0] == [0.0, 0.0]
    assert run([{"ulasan": "main slot gacor di sini"}, {"ulasan": "link daftar ada di profil"},
                {"ulasan": "depo murah"}])[0] == [0.4] * 3


def test_anonymous_copies_in_a_mixed_column_are_flagged():
    text = "aplikasi ini sangat membantu sekali untuk belanja harian"
    rows = [{"nama": "Pembeli", "ulasan": text}] * 6 + [{"nama": "budi", "ulasan": "jelek lambat terus error waktu bayar"}]
    assert run(rows)[0] == [0.5] * 6 + [0.0]
    rows = [{"nama": "Pembeli", "ulasan": text}] * 2 + [{"nama": "budi", "ulasan": "jelek lambat terus error waktu bayar"}]
    assert run(rows)[0] == [0.0] * 3
