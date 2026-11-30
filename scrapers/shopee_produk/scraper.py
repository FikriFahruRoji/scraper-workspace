"""Scraping daftar produk Shopee berdasarkan kata kunci.

Shopee merender hasil pencarian di server dan, untuk sesi yang dianggap
otomatis, hanya menyajikan belasan kartu tanpa paginasi yang berfungsi.
Scraper ini membaca kartu tersebut dari DOM, mengurutkannya di sisi kita, dan
bila diminta membuka tiap halaman produk untuk melengkapi detail.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Callable, Optional
from urllib.parse import urlencode

from shopee_common import (
    BASE,
    ShopeeSession,
    clean_text,
    login as shopee_login,
    parse_product,
    product_url,
)

SORTS = {
    "relevan": "Relevan",
    "terlaris": "Terlaris",
    "harga_rendah": "Harga terendah",
    "harga_tinggi": "Harga tertinggi",
}

_CARDS_JS = r"""
() => Array.from(document.querySelectorAll('a[href*="-i."]')).map((a) => {
  const img = a.querySelector('img[src*="susercontent"]');
  return {
    href: a.href || '',
    label: a.getAttribute('aria-label') || '',
    text: (a.innerText || '').trim(),
    image: img ? (img.currentSrc || img.src) : '',
  };
})
"""

_DETAIL_JS = r"""
() => {
  const text = (sel) => { const el = document.querySelector(sel); return el ? (el.innerText || '').trim() : ''; };
  return {
    title: document.title || '',
    heading: text('h1'),
    shop: text('.page-product__shop a, a[href^="/shop/"]'),
    body: (document.body.innerText || '').slice(0, 6000),
    description: text('.product-detail, [class*="product-detail__"]'),
  };
}
"""

_SOLD_RE = re.compile(r"([\d.,]+)\s*(RB|JT|K|M)?\+?\s*Terjual", re.I)
_PRICE_RE = re.compile(r"Rp\s*([\d.]+)")
_DISCOUNT_RE = re.compile(r"-(\d+)%")
_RATING_RE = re.compile(r"\b([1-5][.,]\d)\b")
_LOCATION_RE = re.compile(r"Dikirim Dari\s*\n?\s*([^\n]+)")


def _to_int(text: str) -> Optional[int]:
    digits = re.sub(r"[^\d]", "", text or "")
    return int(digits) if digits else None


def _sold(text: str) -> int:
    match = _SOLD_RE.search(text or "")
    if not match:
        return 0
    value = match.group(1).replace(".", "").replace(",", ".")
    try:
        number = float(value)
    except ValueError:
        return 0
    unit = (match.group(2) or "").upper()
    return int(number * {"RB": 1_000, "K": 1_000, "JT": 1_000_000, "M": 1_000_000}.get(unit, 1))


def _from_card(card: dict, keyword: str) -> Optional[dict]:
    href = card.get("href") or ""
    try:
        shopid, itemid = parse_product(href)
    except ValueError:
        return None
    label = re.sub(r"^View product:\s*", "", card.get("label") or "", flags=re.I)
    text = card.get("text") or ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    name = clean_text(label) or next(
        (line for line in lines if not line.startswith(("-", "Rp"))), "")
    price_match = _PRICE_RE.search(text)
    price = _to_int(price_match.group(1)) if price_match else None
    discount = _DISCOUNT_RE.search(text)
    return {
        "nama_produk": name,
        "harga": price,
        "harga_min": price,
        "harga_max": price,
        "harga_sebelum_diskon": None,
        "diskon_persen": int(discount.group(1)) if discount else 0,
        "rating": 0.0,
        "jumlah_ulasan": 0,
        "terjual": _sold(text),
        "suka": 0,
        "toko": "",
        "lokasi_toko": "",
        "shop_id": shopid,
        "item_id": itemid,
        "url_produk": product_url(shopid, itemid),
        "gambar": card.get("image") or "",
        "kata_kunci": keyword,
    }


def _enrich(session: ShopeeSession, row: dict, deadline: float, log) -> None:
    """Lengkapi satu baris dari halaman produk (opsi 'ambil detail')."""
    if time.time() > deadline:
        return
    shopid, itemid = row.get("shop_id"), row.get("item_id")
    if not shopid or not itemid:
        return
    try:
        session.open(product_url(shopid, itemid), wait=4000)
        detail = session.page.evaluate(_DETAIL_JS) or {}
    except Exception as exc:  # noqa: BLE001
        log(f"Detail {itemid} dilewati: {type(exc).__name__}")
        return
    body = detail.get("body") or ""
    heading = clean_text(detail.get("heading")) or clean_text(
        (detail.get("title") or "").split("|")[0].replace("Jual ", ""))
    row["nama_produk"] = heading or row.get("nama_produk")
    row["toko"] = clean_text(detail.get("shop")) or row.get("toko")
    row["deskripsi"] = clean_text(detail.get("description"))
    price = _PRICE_RE.search(body)
    if price:
        row["harga"] = _to_int(price.group(1))
    if _SOLD_RE.search(body):
        row["terjual"] = _sold(body)
    rating = _RATING_RE.search(body)
    if rating:
        row["rating"] = float(rating.group(1).replace(",", "."))
    location = _LOCATION_RE.search(body)
    if location:
        row["lokasi_toko"] = clean_text(location.group(1))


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
    count: int = 300,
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
    """Ambil daftar produk dari hasil pencarian Shopee."""
    log = log_cb or (lambda _message: None)
    keyword = clean_text(keyword)
    if not keyword:
        return {"rows": [], "error": "Kata kunci pencarian kosong.", "message": "Kata kunci pencarian kosong."}

    target = max(0, int(count or 0))
    deadline = time.time() + max(1, int(max_minutes or 10)) * 60
    sort_label = SORTS.get(sort, SORTS["relevan"])
    rows: list[dict] = []
    seen: set[tuple] = set()

    session = ShopeeSession(user_data_dir, headless=headless, real_chrome=real_chrome, log_cb=log)
    try:
        log(f"Membuka pencarian Shopee: {keyword}")
        session.open(f"{BASE}/search?{urlencode({'keyword': keyword})}", wait=7000)
        if "/buyer/login" in session.page.url:
            return {"rows": [], "error": "login_required",
                    "message": "Shopee meminta login. Klik Login platform lalu coba lagi."}
        if "/verify/" in session.page.url:
            return {"rows": [], "error": "login_required",
                    "message": "Shopee meminta verifikasi. Klik Login platform untuk membuka browser."}

        cards = session.page.evaluate(_CARDS_JS) or []
        if len(cards) < 12:
            session.scroll(times=2, pause_ms=1800)
            cards = session.page.evaluate(_CARDS_JS) or []
        for card in cards:
            row = _from_card(card, keyword)
            if not row:
                continue
            key = (row["shop_id"], row["item_id"])
            if key in seen:
                continue
            seen.add(key)
            rows.append(row)
        log(f"{len(rows)} produk ditemukan di halaman pencarian.")
        if len(rows) < 30:
            log("Shopee membatasi hasil pencarian untuk sesi otomatis; "
                "gunakan kata kunci lain untuk menambah cakupan.")
        if checkpoint_cb and rows:
            checkpoint_cb(rows)

        if only_discount:
            rows = [row for row in rows if row.get("diskon_persen")]
        low = max(0, int(price_min or 0))
        high = max(0, int(price_max or 0))
        if low:
            rows = [row for row in rows if (row.get("harga") or 0) >= low]
        if high:
            rows = [row for row in rows if (row.get("harga") or 0) <= high]
        # Urutkan sebelum memotong, agar "Terlaris"/"Harga" memilih N produk teratas yang benar.
        rows = _sort(rows, sort)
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
        log(f"Selesai: {len(rows)} produk ({sort_label}).")
        return {
            "rows": rows,
            "error": None,
            "message": "",
            "stop_reason": "habis",
            "keyword": keyword,
            "sort": sort,
            "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    except Exception as exc:  # noqa: BLE001
        log(f"Gagal: {type(exc).__name__}: {exc}")
        message = f"{type(exc).__name__}: {exc}"
        return {"rows": rows, "error": message, "message": message}
    finally:
        session.close()


def login(*, user_data_dir: Optional[str] = None, real_chrome: bool = True,
          timeout_s: int = 600, stop_event=None) -> dict:
    """Buka browser tampak untuk login Shopee (dipakai kedua sumber Shopee)."""
    return shopee_login(user_data_dir=user_data_dir, real_chrome=real_chrome,
                        timeout_s=timeout_s, stop_event=stop_event)
