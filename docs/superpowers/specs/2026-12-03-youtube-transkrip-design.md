# YouTube Transkrip — design

Date: 2026-12-03 · Status: draft, menunggu persetujuan

## Intent

Ambil transkrip (caption) video YouTube dari link, mirip NotebookLM/Gemini, lalu pecah per baris seukuran kalimat
supaya bisa dianalisis bareng data lain di pipeline yang sudah ada (sentimen, topik, NER, kata pembeda).

## Goals

- Sumber baru **YouTube Transkrip** (`youtube_transkrip`) di katalog, terpisah dari sumber YouTube (komentar).
- Input beberapa link/ID video sekaligus, satu per baris.
- Satu dataset hasil, satu baris per kalimat/segmen, dengan timestamp.
- Terdeteksi sebagai **keluarga C (Berita)** supaya rekomendasi analisisnya langsung pas.

## Non-goals

- Speech-to-text (Whisper dsb.) untuk video tanpa caption. Video seperti itu dilewati dengan pesan jelas.
- Pemulihan tanda baca dengan model.
- Ambil semua video dari channel/playlist (bisa jadi fitur lanjutan).
- Terjemahan caption.

## Anti-goals

- Tidak memakai login, tidak melewati CAPTCHA, verifikasi usia, atau kontrol akses (sama seperti scraper komentar).
- Tidak menambah dependency baru.
- Tidak merusak scraper komentar YouTube yang sudah ada.

## Approaches

1. **Kartu sumber baru** — dipilih. Datanya beda jenis dari komentar; deteksi keluarga jalan per sumber, jadi
   sumber sendiri langsung terbaca sebagai keluarga C. Kekurangan: katalog jadi 21 sumber.
2. Mode "Komentar / Transkrip" di kartu YouTube yang ada — ditolak. Form bercabang, dan sumber `youtube` = keluarga B,
   sehingga rekomendasi akan salah (jaringan balasan, suka) kecuali deteksi diakali per mode.
3. Library `youtube-transcript-api` — ditolak. Menambah dependency, padahal halaman tonton yang sudah diambil scraper
   komentar memuat daftar caption (`ytInitialPlayerResponse` → `captionTracks`).

## Decisions (dari percakapan)

- **Pemecahan kombinasi:**
  - Caption **manual** (bertanda baca): gabung semua segmen, potong per kalimat di `.`, `?`, `!`, `…`.
    `mulai_detik` = awal segmen pertama kalimat, `selesai_detik` = akhir segmen terakhir.
  - Caption **auto-generated** (tanpa tanda baca): gabung segmen jadi jendela ~20–30 detik, dipotong di jeda bicara.
- Pilihan bahasa caption: default Indonesia; kalau tidak ada, pakai caption yang tersedia (manual didahulukan dari auto).

## Kolom dataset

`video_id`, `judul_video`, `channel`, `tanggal_upload`, `url`, `bahasa`, `jenis_caption` (manual/auto),
`urutan`, `mulai_detik`, `selesai_detik`, `teks`.

## Yang disentuh

- `scrapers/youtube_transkrip/scraper.py` — fungsi `scrape_transcripts(...)` dengan pola callback yang sama dengan
  scraper lain (log, progress, stop, checkpoint, batas waktu).
- `workspace_app/sources.py` — LABELS, FUNCTIONS.
- `workspace_app/studio.py` — kartu katalog (Media Sosial).
- `workspace_app/views.py` — form (link per baris, bahasa) dan catatan metode.
- `workspace_app/preprocess.py` — `TEXT_COLUMNS["youtube_transkrip"] = ["teks"]`.
- `workspace_app/families.py` — `SOURCE_FAMILIES["youtube_transkrip"] = ("C",)`.
- `workspace_app/ui.py` — warna brand.
- README (jumlah sumber, tabel sumber), i18n bila ada string baru.
- `tests/test_youtube_transkrip.py` dengan fixture halaman/caption offline.

## Calls gue (koreksi kalau salah)

- **Kode halaman tonton dipakai ulang** dari `scrapers/youtube/scraper.py`. Bagian yang dibagi (validasi URL/ID,
  `_load_watch_page`, `_extract_assignment`, `_parse_video`, `_playability_error`) dipindah ke `scrapers/_shared/`
  atau diimpor, terserah builder, asal scraper komentar tetap lulus tesnya.
- **Ambil isi caption** dari `baseUrl` di `captionTracks` dengan `fmt=json3`, lewat sesi stealth yang sama.
  Kalau YouTube mengembalikan kosong (kadang minta token tambahan), builder boleh pakai jalur cadangan lewat browser;
  kalau tetap gagal, video itu dilaporkan gagal dan video lain tetap jalan.
- **Pengelompokan keluarga C:** `news.GROUP_COLUMNS` saat ini hanya `portal`, `sumber_data`. Tambah `channel` lalu
  `judul_video` (setelah yang lama) supaya "kata pembeda" dan "sentimen per portal" bisa jalan per channel, atau per
  video kalau semua video dari satu channel. Builder cek ini tidak mengubah deteksi dataset lain.
- Jendela auto: target ~25 detik, potong di jeda ≥1,5 detik setelah ≥15 detik, paksa potong di 35 detik.
  Angka final boleh disetel builder dari data nyata.
- Batas jumlah link per job: 50.

## Diserahkan ke builder

- Detail pemisah kalimat (singkatan seperti "dr.", "dll.", angka desimal).
- Pesan error per video dan ringkasan job.

## Revisi 2026-12-03 (setelah uji live)

- URL caption (`timedtext`) sekarang memuat `exp=xpe` dan mengembalikan isi kosong tanpa token bukti asal
  dari pemutar YouTube. Jalur `fmt=json3` tidak dipakai lagi.
- Disetujui pengguna: transkrip dibaca dari panel **Tampilkan transkrip** di halaman video, lewat browser
  (klik tombol, baca baris panel), seperti orang yang membuka panel itu. Tidak ada token yang diakali.
- Panel versi sekarang tidak punya pemilih bahasa, jadi input bahasa dihapus. Kolom `bahasa` dan
  `jenis_caption` diambil dari trek caption default di `ytInitialPlayerResponse`.
- Teks panel sudah bertanda baca, termasuk caption otomatis. Semua video dipecah per kalimat; kalimat > 35 detik
  dipotong per jeda bicara (aturan jendela yang sama). `selesai_detik` = waktu mulai baris panel berikutnya.
