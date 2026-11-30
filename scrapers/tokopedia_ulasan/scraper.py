"""Scraping ulasan produk Tokopedia dari URL produk.

Halaman produk memuat daftar ulasan lewat GraphQL ``productReviewList``. Request
aslinya direkam saat halaman digulir ke bagian ulasan, lalu diputar ulang untuk
halaman berikutnya. Filter bintang dan media diterapkan pada hasil yang
terkumpul supaya nilainya tidak bergantung pada kode filter internal Tokopedia.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Callable, Optional

from tokopedia_common import (
    TokopediaError,
    TokopediaSession,
    clean_text,
    normalize_review,
    parse_products,
)

MAX_PAGES = 400

_META_JS = r"""
() => {
  const text = (sel) => { const el = document.querySelector(sel); return el ? (el.innerText || '').trim() : ''; };
  return {
    title: document.title || '',
    heading: text('h1, [data-testid=lblPDPDetailProductName]'),
    shop: text('[data-testid=llbPDPFooterShopName], [data-testid=shopNameHeader]'),
  };
}
"""


def _page_patch(meta: dict, page: int) -> dict:
    variables = meta["body"][0].get("variables") or {}
    if isinstance(variables.get("page"), int):
        return {"page": page}
    for key in ("start", "offset"):
        if isinstance(variables.get(key), int):
            return {key: (page - 1) * 10}
    return {"page": page}


def _review_node(payload) -> dict:
    for entry in payload if isinstance(payload, list) else [payload]:
        data = (entry or {}).get("data") or {}
        for value in data.values():
            if isinstance(value, dict) and ("list" in value or "count" in value):
                return value
    return {}


def scrape_reviews(
    *,
    urls: str = "",
    url_input: str = "",
    count: int = 300,
    rating=None,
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
    """Ambil ulasan dari satu atau beberapa URL produk Tokopedia."""
    log = log_cb or (lambda _message: None)
    try:
        products = parse_products(urls or url_input)
    except ValueError as exc:
        return {"rows": [], "error": "input", "message": str(exc)}

    target = max(0, int(count or 0))
    deadline = time.time() + max(1, int(max_minutes or 10)) * 60
    rows: list[dict] = []
    seen: set[str] = set()
    stop_reason = "habis"
    star = int(rating or 0)
    last_error = ""

    session = TokopediaSession(user_data_dir, headless=headless, real_chrome=real_chrome, log_cb=log)
    try:
        for index, url in enumerate(products, 1):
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

            log(f"Produk {index}/{len(products)}: membuka {url}")
            try:
                meta = session.review_meta(url)
                meta_info = session.page.evaluate(_META_JS) or {}
            except TokopediaError as exc:
                last_error = str(exc)
                log(f"Produk {index} dilewati: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {exc}"
                log(f"Produk {index} dilewati: {last_error}")
                continue
            product = clean_text(meta_info.get("heading") or (meta_info.get("title") or "").split("|")[0])
            shop = clean_text(meta_info.get("shop"))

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
                        last_error = str(exc)
                        log(f"Produk {index} tidak bisa dibaca: {exc}")
                        break
                    log(f"Halaman {page} berhenti: {exc}")
                    stop_reason = "habis"
                    break
                node = _review_node(payload)
                items = node.get("list") or []
                signature = tuple(str(item.get("id") or item.get("feedbackID")) for item in items[:3]
                                  if isinstance(item, dict))
                if items and signature == last_signature:
                    log(f"Halaman {page} mengulang ulasan yang sama; berhenti.")
                    stop_reason = "habis"
                    break
                last_signature = signature
                added = 0
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    review = normalize_review(item, product=product, shop=shop, url=url)
                    key = review["id_ulasan"]
                    if not key or key in seen:
                        continue
                    if star and review["rating"] != star:
                        continue
                    if media and not (review["foto"] or review["video"]):
                        continue
                    if not include_replies:
                        review["balasan_penjual"] = ""
                        review["tanggal_balasan"] = ""
                    seen.add(key)
                    rows.append(review)
                    added += 1
                    if target and len(rows) >= target:
                        break
                log(f"Halaman {page}: +{added} · total {len(rows)} ulasan")
                if checkpoint_cb and added:
                    checkpoint_cb(rows)
                if not items or node.get("hasNext") is False:
                    stop_reason = "habis"
                    break
                page += 1

        if target:
            rows = rows[:target]
        if not rows and last_error:
            log(f"Gagal: {last_error}")
            return {"rows": [], "error": "tokopedia", "message": last_error}
        log(f"Selesai: {len(rows)} ulasan dari {len(products)} produk.")
        return {
            "rows": rows,
            "error": None,
            "message": "",
            "stop_reason": stop_reason,
            "products": products,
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
