"""Scraping ulasan produk Shopee dari URL produk.

Halaman produk Shopee merender ulasan langsung di DOM (``data-cmtid``) dan
mengganti halaman ulasan lewat tombol panah, tanpa API yang bisa dipanggil
ulang. Karena itu scraper membaca DOM lalu menekan tombol "halaman berikutnya"
seperti pengguna. Profil browser dipakai bersama dengan sumber Shopee Produk.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from shopee_common import (
    BASE,
    ShopeeSession,
    clean_text,
    login as shopee_login,
    parse_products,
    product_url,
)

FILTER_TEXT = {5: "5 bintang", 4: "4 bintang", 3: "3 bintang", 2: "2 bintang", 1: "1 bintang"}
MEDIA_TEXT = "Dengan Media"
MAX_PAGES = 200

_EXTRACT_JS = r"""
() => Array.from(document.querySelectorAll('[data-cmtid]')).map((root) => {
  const text = (root.innerText || '').trim();
  const userLink = root.querySelector('a[href^="/shop/buyer/"]');
  const media = Array.from(root.querySelectorAll('img[src*="susercontent"]'))
    .map((img) => img.src).filter(Boolean);
  return {
    id: root.getAttribute('data-cmtid') || '',
    user: userLink ? (userLink.innerText || '').trim() : '',
    stars: root.querySelectorAll('.icon-rating-solid, [class*="rating-solid"]').length,
    media,
    text,
  };
})
"""

_META_JS = r"""
() => {
  const shopLink = document.querySelector('.page-product__shop a, a[href^="/shop/"]');
  const heading = document.querySelector('h1');
  return {
    title: document.title || '',
    shop: shopLink ? (shopLink.innerText || '').trim() : '',
    heading: heading ? (heading.innerText || '').trim() : '',
  };
}
"""

_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})")
_VARIATION_RE = re.compile(r"Variasi:\s*([^\n|]+)", re.I)
_USEFUL_RE = re.compile(r"^\s*(\d+)\s*$")


def _parse_review(raw: dict, *, product: str, shop: str, shopid: int, itemid: int) -> dict:
    text = str(raw.get("text") or "")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    user = clean_text(raw.get("user")) or (lines[0] if lines else "Pembeli")
    date = ""
    clock = ""
    variation = ""
    comment_lines: list[str] = []
    useful = 0
    reply = ""
    reply_date = ""
    in_reply = False

    for line in lines[1:]:
        if re.search(r"balasan penjual", line, re.I):
            in_reply = True
            rest = re.split(r"balasan penjual\s*:?", line, flags=re.I)[-1].strip()
            if rest:
                reply = rest
            continue
        match = _DATE_RE.search(line)
        if match and not date:
            date, clock = match.group(1), match.group(2)
            found = _VARIATION_RE.search(line)
            if found:
                variation = clean_text(found.group(1))
            continue
        if line.lower().startswith("variasi:") and not variation:
            variation = clean_text(line.split(":", 1)[-1])
            continue
        if _USEFUL_RE.match(line):
            useful = int(line)
            continue
        if in_reply:
            reply = clean_text(f"{reply} {line}")
            reply_date = reply_date or (date if _DATE_RE.search(line) else "")
        else:
            comment_lines.append(line)

    return {
        "id_ulasan": raw.get("id") or "",
        "nama": user,
        "rating": int(raw.get("stars") or 0),
        "tanggal": date,
        "waktu": f"{date}T{clock}:00" if date and clock else "",
        "ulasan": clean_text(" ".join(comment_lines)),
        "variasi": variation,
        "foto": " | ".join(dict.fromkeys(raw.get("media") or [])),
        "video": "",
        "berguna": useful,
        "balasan_penjual": reply,
        "tanggal_balasan": reply_date,
        "produk": product,
        "toko": shop,
        "shop_id": shopid,
        "item_id": itemid,
        "url_produk": product_url(shopid, itemid),
    }


def _next_page(session: ShopeeSession, before: list[str]) -> bool:
    """Tekan panah halaman ulasan berikutnya; True bila daftar ulasan berubah."""
    clicked = session.page.evaluate(
        """() => { const b = document.querySelector(
             '.product-ratings__page-controller .shopee-icon-button--right');
           if (!b) return false; b.click(); return true; }"""
    )
    if not clicked:
        return False
    for _ in range(10):
        session.page.wait_for_timeout(600)
        ids = session.page.evaluate(
            "() => Array.from(document.querySelectorAll('[data-cmtid]')).map(e => e.getAttribute('data-cmtid'))"
        )
        if ids != before:
            return True
    return False


def scrape_reviews(
    *,
    urls: str = "",
    url_input: str = "",
    count: int = 300,
    rating: Any = None,
    media: bool = False,
    include_replies: bool = True,
    max_minutes: int = 10,
    headless: bool = True,
    user_data_dir: Optional[str] = None,
    real_chrome: bool = False,
    stop_event=None,
    log_cb: Optional[Callable[[str], None]] = None,
    checkpoint_cb=None,
    **_compat,
) -> dict:
    """Ambil ulasan dari satu atau beberapa URL produk Shopee."""
    log = log_cb or (lambda _message: None)
    try:
        products = parse_products(urls or url_input)
    except ValueError as exc:
        return {"rows": [], "error": str(exc), "message": str(exc)}

    target = max(0, int(count or 0))
    deadline = time.time() + max(1, int(max_minutes or 10)) * 60
    rows: list[dict] = []
    seen: set[str] = set()
    stop_reason = "habis"

    session = ShopeeSession(user_data_dir, headless=headless, real_chrome=real_chrome, log_cb=log)
    try:
        for index, (shopid, itemid) in enumerate(products, 1):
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

            log(f"Produk {index}/{len(products)}: membuka {product_url(shopid, itemid)}")
            session.open(product_url(shopid, itemid), wait=7000)
            if "/buyer/login" in session.page.url:
                return {"rows": rows, "error": "login_required",
                        "message": "Shopee meminta login. Klik Login platform lalu coba lagi."}
            if "/verify/" in session.page.url:
                return {"rows": rows, "error": "login_required",
                        "message": "Shopee meminta verifikasi. Klik Login platform untuk membuka browser."}

            meta = session.page.evaluate(_META_JS) or {}
            product = clean_text(meta.get("heading") or meta.get("title", "").split("|")[0]
                                 .replace("Jual ", ""))
            shop = clean_text(meta.get("shop"))

            if media or rating in FILTER_TEXT:
                label = MEDIA_TEXT if media else FILTER_TEXT[rating]
                clicked = session.page.evaluate(
                    """(label) => {
                      const nodes = Array.from(document.querySelectorAll(
                        '.product-rating-overview__filter, .product-rating-overview *'));
                      const hit = nodes.find((el) => (el.innerText || '').trim().toLowerCase()
                        === label.toLowerCase());
                      if (!hit) return false; hit.click(); return true;
                    }""", label)
                if clicked:
                    session.page.wait_for_timeout(2500)
                    log(f"Filter ulasan: {label}")

            total = session.page.evaluate(
                """() => { const el = document.querySelector('.product-rating-overview');
                  const m = el ? (el.innerText || '').match(/([\\d.]+)\\s*Penilaian/i) : null;
                  return m ? m[1] : ''; }""")
            log(f"Produk: {product[:60] or itemid} · {total or '?'} penilaian")

            pages = 0
            stagnant = 0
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
                if pages >= MAX_PAGES:
                    stop_reason = "batas_halaman"
                    break

                raw = session.page.evaluate(_EXTRACT_JS) or []
                ids = [item.get("id") for item in raw]
                added = 0
                for item in raw:
                    key = str(item.get("id") or "")
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    rows.append(_parse_review(item, product=product, shop=shop,
                                              shopid=shopid, itemid=itemid))
                    added += 1
                    if target and len(rows) >= target:
                        break
                pages += 1
                if checkpoint_cb and added:
                    checkpoint_cb(rows)
                log(f"Halaman {pages}: +{added} · total {len(rows)} ulasan")
                stagnant = stagnant + 1 if not added else 0
                if stagnant >= 2:
                    stop_reason = "habis"
                    break
                if not _next_page(session, ids):
                    stop_reason = "habis"
                    break

        if target:
            rows = rows[:target]
        log(f"Selesai: {len(rows)} ulasan dari {len(products)} produk.")
        return {
            "rows": rows,
            "error": None,
            "message": "",
            "stop_reason": stop_reason,
            "products": [{"shop_id": shop, "item_id": item} for shop, item in products],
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
