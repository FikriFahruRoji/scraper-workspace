"""Scraping daftar produk Tokopedia berdasarkan kata kunci.

Halaman pencarian Tokopedia mengambil daftar produk lewat GraphQL. Request itu
direkam saat halaman dibuka lalu diputar ulang untuk halaman berikutnya, jadi
hasilnya lengkap dengan harga, diskon, rating, jumlah terjual, toko, dan kota.
Opsi **Ambil detail** membuka tiap halaman produk untuk melengkapi deskripsi.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Callable, Optional

from tokopedia_common import (
    TokopediaError,
    TokopediaSession,
    clean_text,
    discount_percent,
    normalize_product,
    product_key,
    product_url,
    rupiah,
    sold_count,
)

SORTS = {
    "relevan": "Relevan",
    "terlaris": "Terlaris",
    "harga_rendah": "Harga terendah",
    "harga_tinggi": "Harga tertinggi",
}
MAX_PAGES = 60

_DETAIL_JS = r"""
() => {
  const text = (sel) => { const el = document.querySelector(sel); return el ? (el.innerText || '').trim() : ''; };
  return {
    title: document.title || '',
    heading: text('h1, [data-testid=lblPDPDetailProductName]'),
    shop: text('[data-testid=llbPDPFooterShopName], [data-testid=shopNameHeader]'),
    price: text('[data-testid=lblPDPDetailProductPrice]'),
    sold: text('[data-testid=lblPDPDetailProductSoldCounter]'),
    body: (document.body.innerText || '').slice(0, 8000),
    description: text('[data-testid=lblPDPDescriptionProduk]'),
  };
}
"""

_CARDS_JS = r"""
() => Array.from(document.querySelectorAll('a[href*="extParam"], a[href*="/product/"]')).map((a) => {
  let card = a;
  for (let i = 0; i < 4 && card.parentElement; i++) {
    card = card.parentElement;
    if ((card.innerText || '').includes('Rp')) break;
  }
  return {href: a.href || '', text: (card.innerText || '').slice(0, 600)};
})
"""


def _from_card(card: dict, keyword: str) -> Optional[dict]:
    """Cadangan bila GraphQL menolak: baca satu kartu hasil pencarian dari DOM."""
    href = card.get("href") or ""
    if not href:
        return None
    text = card.get("text") or ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    name = next((line for line in lines
                 if not re.match(r"^[-+]?\d+%$", line) and not line.startswith("Rp")
                 and "Hemat" not in line and "Terjual" not in line), "")
    if not name:
        return None
    price = rupiah(text)
    tail = [line for line in lines if not line.startswith(("Rp", "Hemat", "Terjual"))
            and not re.match(r"^[-+]?\d+%$", line) and line != name]
    rating_line = next((line for line in tail if re.fullmatch(r"[1-5](?:[.,]\d)?", line)), "")
    shop = tail[-2] if len(tail) >= 2 else ""
    city = tail[-1] if tail else ""
    url = product_url(href)
    discount = discount_percent(text)
    sold = sold_count(text)
    original = None
    prices = re.findall(r"Rp\s*([\d.]+)", text)
    if len(prices) > 1:
        try:
            original = int(re.sub(r"[^\d]", "", prices[1]))
        except ValueError:
            original = None
    return {
        "nama_produk": clean_text(name),
        "harga": price,
        "harga_min": price,
        "harga_max": price,
        "harga_sebelum_diskon": original,
        "diskon_persen": discount,
        "rating": float(rating_line.replace(",", ".")) if rating_line else 0.0,
        "jumlah_ulasan": 0,
        "terjual": sold,
        "toko": clean_text(shop),
        "lokasi_toko": clean_text(city),
        "id_produk": product_key(url),
        "url_produk": url,
        "gambar": "",
        "kata_kunci": keyword,
    }


def _page_patch(meta: dict, page: int) -> dict:
    """Cari variabel nomor halaman pada request GraphQL dan ubah nilainya.

    Pencarian Tokopedia memakai satu string ``params`` dengan ``start`` sebagai
    offset; ``page`` harus tetap 1 karena server menganggap ``page=2`` sebagai
    permintaan kosong. ``rows`` dipakai untuk menghitung offset.
    """
    variables = meta["body"][0].get("variables") or {}
    if isinstance(variables.get("page"), int):
        return {"page": page}
    for key in ("start", "offset"):
        if isinstance(variables.get(key), int):
            return {key: (page - 1) * 60}
    params = variables.get("params")
    if isinstance(params, str):
        match = re.search(r"(?:^|&)rows=(\d+)", params)
        rows = max(1, int(match.group(1))) if match else 60
        if re.search(r"(?:^|&)page=\d+", params):
            params = re.sub(r"(^|&)page=\d+", r"\g<1>page=1", params)
        if re.search(r"(?:^|&)start=\d+", params):
            params = re.sub(r"(^|&)start=\d+", rf"\g<1>start={(page - 1) * rows}", params)
        else:
            params = f"{params}&start={(page - 1) * rows}"
        return {"params": params}
    return {"page": page}


def _looks_product(item: dict) -> bool:
    """True bila entri benar-benar produk, bukan label atau media di dalamnya."""
    for key in ("product", "productData", "productInfo", "productV5"):
        nested = item.get(key)
        if isinstance(nested, dict):
            item = {**item, **nested}
            break
    url = str(item.get("url") or item.get("productUrl") or "")
    if "tokopedia.com/" not in url:
        return False
    path = url.split("tokopedia.com/", 1)[1].split("?", 1)[0].strip("/")
    return path.count("/") >= 1 and bool(item.get("shop") or item.get("price") or item.get("priceInt"))


def _items(payload) -> list[dict]:
    """Ambil daftar produk dari bentuk respons GraphQL yang berbeda-beda.

    Entri bisa berupa produk langsung atau dibungkus kunci seperti ``product``.
    Semua daftar dict diperiksa, lalu daftar terpanjang yang isinya produk
    dijadikan hasil.
    """
    best: list = []
    stack = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            stack.extend(value for value in node.values() if isinstance(value, (dict, list)))
        elif isinstance(node, list):
            if (node and isinstance(node[0], dict) and any(_looks_product(entry) for entry in node[:5])
                    and len(node) > len(best)):
                best = node
            stack.extend(entry for entry in node if isinstance(entry, (dict, list)))
    return [entry for entry in best if isinstance(entry, dict)]


def _key_of(item: dict) -> str:
    """Kunci unik entri GraphQL untuk mendeteksi halaman yang berulang."""
    for key in ("product", "productData", "productInfo", "productV5"):
        nested = item.get(key)
        if isinstance(nested, dict):
            item = {**item, **nested}
            break
    return str(item.get("url") or item.get("productUrl") or item.get("id") or "")


def _enrich(session: TokopediaSession, row: dict, deadline: float, log) -> None:
    if time.time() > deadline:
        return
    try:
        session.open(row["url_produk"], wait=5000)
        detail = session.page.evaluate(_DETAIL_JS) or {}
    except Exception as exc:  # noqa: BLE001
        log(f"Detail {row.get('id_produk')} dilewati: {type(exc).__name__}")
        return
    body = detail.get("body") or ""
    heading = clean_text(detail.get("heading")) or clean_text(
        (detail.get("title") or "").split("|")[0].replace("Promo ", "").replace("Jual ", ""))
    if heading:
        row["nama_produk"] = heading
    row["toko"] = clean_text(detail.get("shop")) or row.get("toko")
    row["deskripsi"] = clean_text(detail.get("description"))
    # Halaman detail bisa menampilkan harga varian lain, jadi nilai pencarian
    # dipertahankan dan detail hanya mengisi kolom yang masih kosong.
    price = rupiah(detail.get("price")) or rupiah(body)
    if price and not row.get("harga"):
        row["harga"] = row["harga_min"] = row["harga_max"] = price
    sold = sold_count(detail.get("sold")) or sold_count(body)
    if sold and not row.get("terjual"):
        row["terjual"] = sold
    rating = re.search(r"bintang\s*\n?\s*([1-5](?:[.,]\d)?)", body, re.I) or re.search(
        r"\b([1-5][.,]\d)\b\s*\n?\s*\(", body)
    if rating and not row.get("rating"):
        row["rating"] = float(rating.group(1).replace(",", "."))
    city = re.search(r"Kota\s+[A-Z][^\n]{1,40}|Kab(?:upaten)?\.?\s+[A-Z][^\n]{1,40}", body)
    if city and not row.get("lokasi_toko"):
        row["lokasi_toko"] = clean_text(city.group(0))


def _sort(rows: list[dict], sort: str) -> list[dict]:
    if sort == "harga_rendah":
        return sorted(rows, key=lambda row: (row.get("harga") is None, row.get("harga") or 0))
    if sort == "harga_tinggi":
        return sorted(rows, key=lambda row: (row.get("harga") or 0), reverse=True)
    if sort == "terlaris":
        return sorted(rows, key=lambda row: row.get("terjual") or 0, reverse=True)
    return rows


def scrape_products(
    *,
    keyword: str,
    count: int = 100,
    sort: str = "relevan",
    price_min: int = 0,
    price_max: int = 0,
    only_discount: bool = False,
    detail: bool = False,
    max_minutes: int = 10,
    headless: bool = True,
    user_data_dir: Optional[str] = None,
    real_chrome: bool = False,
    stop_event=None,
    log_cb: Optional[Callable[[str], None]] = None,
    checkpoint_cb=None,
    **_compat,
) -> dict:
    """Ambil daftar produk dari hasil pencarian Tokopedia."""
    log = log_cb or (lambda _message: None)
    keyword = clean_text(keyword)
    if not keyword:
        return {"rows": [], "error": "input", "message": "Kata kunci pencarian kosong."}

    target = max(0, int(count or 0))
    deadline = time.time() + max(1, int(max_minutes or 10)) * 60
    rows: list[dict] = []
    seen: set[str] = set()
    stop_reason = "habis"
    low = max(0, int(price_min or 0))
    high = max(0, int(price_max or 0))

    def accept(row: dict) -> bool:
        """Filter harga/diskon sebelum baris dihitung ke target."""
        price = row.get("harga") or 0
        if low and price < low:
            return False
        if high and price > high:
            return False
        if only_discount and not (row.get("diskon_persen")
                                  or (row.get("harga_sebelum_diskon") or 0) > price):
            return False
        return True

    session = TokopediaSession(user_data_dir, headless=headless, real_chrome=real_chrome, log_cb=log)
    try:
        log(f"Membuka pencarian Tokopedia: {keyword}")
        try:
            meta = session.search_meta(keyword)
        except TokopediaError as exc:
            log(f"Data GraphQL tidak tersedia ({exc}); membaca kartu dari halaman.")
            meta = None

        if meta is None:
            cards = session.page.evaluate(_CARDS_JS) or []
            added = 0
            for card in cards:
                row = _from_card(card, keyword)
                if not row:
                    continue
                key = row["url_produk"] or row["id_produk"]
                if not key or key in seen:
                    continue
                seen.add(key)
                if not accept(row):
                    continue
                rows.append(row)
                added += 1
                if target and len(rows) >= target:
                    break
            log(f"Kartu halaman: +{added} · total {len(rows)} produk")
            if checkpoint_cb and rows:
                checkpoint_cb(rows)
        else:
            page = 1
            last_signature = None
            while True:
                if stop_event is not None and stop_event.is_set():
                    stop_reason = "dibatalkan"
                    break
                if time.time() > deadline:
                    stop_reason = "waktu"
                    log("Batas waktu tercapai; menyimpan hasil yang sudah didapat.")
                    break
                if target and len(rows) >= target:
                    stop_reason = "target"
                    break
                if page > MAX_PAGES:
                    stop_reason = "batas_halaman"
                    break
                try:
                    payload = session.replay(meta, _page_patch(meta, page))
                except TokopediaError as exc:
                    if page == 1:
                        log(f"Data GraphQL ditolak ({exc}); membaca kartu dari halaman.")
                        break
                    log(f"Halaman {page} berhenti: {exc}")
                    stop_reason = "habis"
                    break
                items = _items(payload)
                signature = tuple(_key_of(item) for item in items[:3])
                if items and signature == last_signature:
                    log(f"Halaman {page} mengulang produk yang sama; berhenti.")
                    stop_reason = "habis"
                    break
                last_signature = signature
                added = 0
                for item in items:
                    row = normalize_product(item, keyword)
                    if not row:
                        continue
                    key = row["url_produk"] or row["id_produk"]
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    if not accept(row):
                        continue
                    rows.append(row)
                    added += 1
                    if target and len(rows) >= target:
                        break
                log(f"Halaman {page}: +{added} · total {len(rows)} produk")
                if checkpoint_cb and added:
                    checkpoint_cb(rows)
                if not items:
                    stop_reason = "habis"
                    break
                page += 1

            if not rows and not seen:
                for card in session.page.evaluate(_CARDS_JS) or []:
                    row = _from_card(card, keyword)
                    if not row:
                        continue
                    key = row["url_produk"] or row["id_produk"]
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    if not accept(row):
                        continue
                    rows.append(row)
                    if target and len(rows) >= target:
                        break
                if rows:
                    log(f"Kartu halaman: {len(rows)} produk.")

        if target:
            rows = rows[:target]

        if detail:
            log(f"Melengkapi detail {len(rows)} produk…")
            for row in rows:
                if stop_event is not None and stop_event.is_set():
                    break
                if time.time() > deadline:
                    log("Batas waktu tercapai saat melengkapi detail.")
                    break
                _enrich(session, row, deadline, log)
            if checkpoint_cb:
                checkpoint_cb(rows)

        rows = _sort(rows, sort)
        log(f"Selesai: {len(rows)} produk ({SORTS.get(sort, SORTS['relevan'])}).")
        return {
            "rows": rows,
            "error": None,
            "message": "",
            "stop_reason": stop_reason,
            "keyword": keyword,
            "sort": sort,
            "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    except TokopediaError as exc:
        log(f"Gagal: {exc}")
        return {"rows": rows, "error": "tokopedia", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        log(f"Gagal: {type(exc).__name__}: {exc}")
        return {"rows": rows, "error": "error", "message": f"{type(exc).__name__}: {exc}"}
    finally:
        session.close()
