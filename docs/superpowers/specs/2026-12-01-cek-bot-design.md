# Cek bot di Pra-pemrosesan: desain singkat

Tanggal: 2026-12-01 · Ukuran: perubahan kecil (satu langkah baru di halaman Preprocessing Data)

## Maksud

Pengguna ingin membersihkan data hasil scraping dari teks yang kemungkinan ditulis bot, spam, atau buzzer
**sebelum** dianalisis (sentimen, topik, dan lainnya). Fitur ini dipakai untuk membersihkan data, bukan untuk
menuduh akun tertentu.

- **Tujuan:** setiap baris diberi skor kecurigaan beserta alasan yang bisa dibaca, lalu pengguna memilih apakah
  baris itu cukup ditandai atau dibuang.
- **Bukan tujuan:** vonis pasti bot atau bukan; mendeteksi teks buatan AI (LLM); melatih model.
- **Anti-tujuan:** ulasan asli terbuang diam-diam. Karena itu bawaannya *tandai saja*, dan baris yang dibuang
  tetap bisa dilihat dan diunduh.

## Pendekatan

| | Pendekatan | Untung-rugi | Keputusan |
|---|---|---|---|
| A | Skor berbasis aturan (teks berulang lintas akun, pola spam, posting beruntun, teks tanpa isi) | Ringan, alasannya jelas, jalan di semua sumber; bot yang menulis bervariasi lolos | **Dipilih pengguna** |
| B | Model deteksi teks AI (Hugging Face) | Lemah untuk bahasa Indonesia dan teks pendek, risiko salah buang tinggi, perlu cek lisensi | Tidak dipakai sekarang |
| C | Melatih classifier sendiri | Tidak ada data berlabel | Tidak dipakai |

## Desain (keputusan pengguna)

- Letak: halaman Pra-pemrosesan, bagian **Baris**, sebagai langkah baru "Cek bot/spam".
- Pilihan: **Mati / Tandai saja (bawaan saat dinyalakan) / Buang di atas ambang**.
- Keluaran: kolom `skor_bot` (0–1) dan `alasan_bot` (daftar tanda yang kena, dipisah titik koma).

## Keputusan saya (bisa dikoreksi)

- **Tanda dan bobot.** Skor = jumlah bobot tanda yang kena, dibatasi maksimal 1:
  - teks hampir identik (kosinus TF-IDF ≥ 0,9, memakai `social.near_duplicates`) dengan ≥ 2 akun berbeda,
    atau ≥ 3 salinan kalau tidak ada kolom akun: **0,5**
  - pola spam/promo: nomor HP/WA, tautan, kata kunci promo/judi (misalnya "cek bio", "promo", "gacor",
    "slot", "link di bio"; daftarnya disimpan sebagai berkas resource agar bisa disunting): **0,4**
  - posting beruntun: satu akun mengirim ≥ 5 teks dalam 10 menit (hanya kalau ada kolom akun dan tanggal): **0,3**
  - teks tanpa isi: tidak ada huruf (hanya emoji/simbol/angka) setelah dibersihkan: **0,2**
- **Ambang bawaan 0,5** dan bisa diubah (0,1–1). Dengan ambang ini, satu tanda kuat (teks berulang lintas akun)
  sudah cukup, sedangkan tanda lemah perlu digabung dengan tanda lain.
- **Urutan:** skor dihitung dari **teks asli** (sebelum tautan dan angka dihapus), atas **semua baris**, dan
  **sebelum** langkah "Buang baris duplikat". Kalau duplikat dibuang lebih dulu, bukti salin-tempel ikut hilang.
- **Baris yang dibuang** disimpan sebagai berkas terpisah di pekerjaan yang sama (bisa diunduh), dan jumlahnya
  ditampilkan di Laporan langkah (`bot_dibuang`).
- Kolom akun dan tanggal dideteksi otomatis (`social.author_column`, `analysis.date_columns`). Tanda yang
  butuh kolom tersebut dilewati, dan hal ini ditulis di laporan.
- Pada halaman dan laporan dicantumkan catatan: "Skor ini indikasi, bukan bukti bot."
- Preset: tetap **Mati** di Ringan dan Lengkap, supaya hasil preprocessing yang sudah ada tidak berubah.

## Diserahkan ke pembuat

- Cara menyimpan berkas baris yang dibuang, mengikuti pola penyimpanan pekerjaan di `jobs.py`.
- (Aplikasi kini hanya berbahasa Indonesia; label baru tidak perlu terjemahan.)
- Tes: tiap tanda, ambang, urutan sebelum penghapusan duplikat, serta mode tandai/buang.
