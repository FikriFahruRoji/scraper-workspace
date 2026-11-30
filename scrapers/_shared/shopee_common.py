"""Perkakas bersama untuk sumber Shopee (produk & ulasan).

Shopee memblokir permintaan HTTP biasa dan sesi browser baru lewat halaman
``/verify/``. Karena itu semua akses lewat ``StealthySession`` dengan profil
persisten: pengguna login sekali (tombol **Login platform**), lalu cookie dan
tanda tangan anti-bot dipakai ulang.

API internal Shopee menolak ``fetch`` mentah dengan ``error 90309999`` karena
tidak ada header ``af-ac-enc-dat``. Modul ini:
  1. menyuntik hook ke halaman untuk merekam respons API yang dipanggil Shopee
     sendiri (selalu bertanda tangan sah), dan
  2. menyimpan header request asli agar request berikutnya bisa diulang.
"""
from __future__ import annotations

import json
import pathlib
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional
from urllib.parse import parse_qs, urlencode, urlsplit

from scrapling.fetchers import StealthySession

BASE = "https://shopee.co.id"
_PROJECT_DIR = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_PROFILE_DIR = _PROJECT_DIR / "shopee" / "sessions" / "profile"

# Cookie yang menandakan pengguna benar-benar login (SPC_U = ID pengguna).
SESSION_COOKIE = "SPC_U"

_ITEM_URL_RE = re.compile(r"-i\.(\d+)\.(\d+)")
_PAIR_RE = re.compile(r"^\s*(\d+)\s*[.\-/]\s*(\d+)\s*$")

_FETCH_JS = """async ({url, headers, method, body}) => {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 45000);
  try {
    const response = await fetch(url, {headers, credentials: 'include', method: method || 'GET',
      body: body || undefined, signal: controller.signal});
    return {status: response.status, url: response.url, text: await response.text()};
  } finally {
    clearTimeout(timer);
  }
}"""

# Hook yang dipasang sebelum navigasi: merekam setiap respons /api/v4/.
_CAPTURE_JS = r"""
(() => {
  if (window.__shopeeApi) return;
  const bucket = [];
  window.__shopeeApi = bucket;
  const keep = (url, text) => {
    try {
      if (!url || String(url).indexOf('/api/v4/') === -1) return;
      bucket.push({url: String(url), text: String(text == null ? '' : text)});
      if (bucket.length > 500) bucket.shift();
    } catch (e) {}
  };
  const originalFetch = window.fetch;
  if (originalFetch) {
    window.fetch = function (input, init) {
      return originalFetch.apply(this, arguments).then((response) => {
        try {
          const url = typeof input === 'string' ? input : (input && input.url) || '';
          response.clone().text().then((text) => keep(url, text)).catch(() => {});
        } catch (e) {}
        return response;
      });
    };
  }
  const open = XMLHttpRequest.prototype.open;
  const send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url) {
    this.__shopeeUrl = url;
    return open.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function () {
    this.addEventListener('load', () => {
      try { keep(this.__shopeeUrl, this.responseText); } catch (e) {}
    });
    return send.apply(this, arguments);
  };
})();
"""

# Header yang diurus browser sendiri; menyalinnya justru membuat fetch gagal.
_SKIP_HEADERS = {
    "cookie", "host", "content-length", "connection", "accept-encoding", "user-agent",
    "sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest", "sec-ch-ua", "sec-ch-ua-mobile",
    "sec-ch-ua-platform", "accept-language", "referer", "origin", "priority",
}

DEFAULT_HEADERS = {
    "accept": "application/json",
    "x-api-source": "pc",
    "x-requested-with": "XMLHttpRequest",
    "x-shopee-language": "id",
    "x-shopee-client-timezone": "Asia/Jakarta",
}


class ShopeeError(RuntimeError):
    """Kegagalan API Shopee yang bisa dilaporkan ke pengguna apa adanya."""

    def __init__(self, message: str, code: Any = None):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- #
# Parsing & format
# --------------------------------------------------------------------------- #

def parse_product(value: str) -> tuple[int, int]:
    """Ambil ``(shopid, itemid)`` dari URL produk Shopee atau pasangan angka.

    Menerima ``https://shopee.co.id/nama-produk-i.123.456``,
    ``.../product/123/456``, ``?shopid=123&itemid=456``, dan ``123.456``.
    """
    text = str(value or "").strip()
    if not text:
        raise ValueError("URL produk kosong.")
    match = _ITEM_URL_RE.search(text)
    if match:
        return int(match.group(1)), int(match.group(2))
    pair = _PAIR_RE.match(text)
    if pair:
        return int(pair.group(1)), int(pair.group(2))
    parts = urlsplit(text)
    if parts.scheme or parts.netloc:
        query = parse_qs(parts.query)
        shop = (query.get("shopid") or query.get("shop_id") or [""])[0]
        item = (query.get("itemid") or query.get("item_id") or [""])[0]
        if shop.isdigit() and item.isdigit():
            return int(shop), int(item)
        path = re.search(r"/product/(\d+)/(\d+)", parts.path)
        if path:
            return int(path.group(1)), int(path.group(2))
    raise ValueError(
        f"Tidak menemukan shopid/itemid pada {text!r}. "
        "Tempel URL produk Shopee yang memuat -i.<shopid>.<itemid>."
    )


def parse_products(values: str | Iterable[str]) -> list[tuple[int, int]]:
    """Parse banyak URL (satu per baris atau dipisah koma), tanpa duplikat."""
    if isinstance(values, str):
        chunks = re.split(r"[\n,;]+", values)
    else:
        chunks = list(values)
    found: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk:
            continue
        pair = parse_product(chunk)
        if pair not in seen:
            seen.add(pair)
            found.append(pair)
    if not found:
        raise ValueError("Isi minimal satu URL produk Shopee.")
    return found


def rupiah(value: Any) -> Optional[int]:
    """Harga Shopee disimpan dalam satuan 1/100.000 rupiah."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number // 100_000 if number else 0


def clean_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def timestamp_iso(seconds: Any) -> str:
    try:
        return datetime.fromtimestamp(int(seconds), tz=timezone.utc).astimezone().isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def date_only(seconds: Any) -> str:
    value = timestamp_iso(seconds)
    return value[:10] if value else ""


def product_url(shopid: int, itemid: int) -> str:
    return f"{BASE}/product/{shopid}/{itemid}"


def _path(url: str) -> str:
    return urlsplit(str(url or "")).path


# --------------------------------------------------------------------------- #
# Sesi browser
# --------------------------------------------------------------------------- #

class ShopeeSession:
    """Satu browser stealth dengan profil persisten untuk semua request Shopee."""

    def __init__(
        self,
        user_data_dir: Optional[str] = None,
        *,
        headless: bool = True,
        real_chrome: bool = False,
        timeout: int = 60_000,
        log_cb: Optional[Callable[[str], None]] = None,
    ):
        self._log = log_cb or (lambda _message: None)
        self._page = None
        self._started = False
        self._headers: dict[str, dict[str, Any]] = {}
        profile = pathlib.Path(user_data_dir or DEFAULT_PROFILE_DIR)
        profile.mkdir(parents=True, exist_ok=True)
        self._session = StealthySession(
            headless=headless,
            real_chrome=real_chrome,
            user_data_dir=str(profile),
            locale="id-ID",
            timezone_id="Asia/Jakarta",
            timeout=timeout,
            load_dom=True,
            network_idle=False,
            retries=1,
            page_setup=self._setup,
        )

    # -- lifecycle --------------------------------------------------------- #
    def __enter__(self) -> "ShopeeSession":
        if not self._started:
            self._session.start()
            self._started = True
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if self._started:
            try:
                self._session.close()
            except Exception:
                pass
        self._started = False
        self._page = None

    # -- page -------------------------------------------------------------- #
    def _setup(self, page) -> None:
        try:
            page.add_init_script(_CAPTURE_JS)
        except Exception:
            pass

    def _keep(self, page) -> None:
        # Scrapling memakai ulang halaman yang sama; pasang listener sekali saja.
        fresh = page is not self._page
        self._page = page
        if fresh:
            try:
                page.on("request", self._remember)
            except Exception:
                pass

    def _remember(self, request) -> None:
        """Simpan header request API asli (termasuk af-ac-enc-dat) per path."""
        try:
            path = _path(request.url)
        except Exception:
            return
        if "/api/v4/" not in path:
            return
        headers = {key: value for key, value in dict(request.headers).items()
                   if key.lower() not in _SKIP_HEADERS}
        if headers:
            self._headers[path] = {
                "headers": headers,
                "method": request.method,
                "url": request.url,
                "body": request.post_data,
            }

    @property
    def page(self):
        if self._page is None:
            raise ShopeeError("Halaman browser Shopee belum terbuka.")
        return self._page

    def open(self, url: str, wait: int = 4000):
        """Buka URL dan kembalikan objek Response Scrapling."""
        if not self._started:
            # Scrapling hanya membuka browser lewat start(); tanpa ini fetch gagal
            # dengan "Context manager has been closed".
            self._session.start()
            self._started = True
        response = self._session.fetch(url, wait=wait, page_action=self._keep)
        return response

    def cookies(self) -> list[dict]:
        try:
            return self.page.context.cookies()
        except Exception:
            return []

    def logged_in(self) -> bool:
        return any(cookie.get("name") == SESSION_COOKIE and cookie.get("value")
                   for cookie in self.cookies())

    def scroll(self, times: int = 1, pause_ms: int = 1800, target: str = "window") -> None:
        """Gulir ke bawah seperti pengguna agar Shopee memuat halaman berikutnya."""
        script = """(target) => {
          const box = target === 'window' ? null : document.querySelector(target);
          const el = box || document.scrollingElement || document.documentElement;
          el.scrollTop = el.scrollHeight;
          if (!box) window.scrollTo(0, document.body.scrollHeight);
          return el.scrollTop;
        }"""
        for _ in range(max(0, times)):
            try:
                self.page.evaluate(script, target)
            except Exception:
                return
            self.page.wait_for_timeout(pause_ms)

    def click_text(self, text: str) -> bool:
        """Klik elemen pertama yang teksnya memuat `text` (tombol/tab Shopee)."""
        script = """(needle) => {
          const nodes = Array.from(document.querySelectorAll('button, a, div[role=button], span'));
          const hit = nodes.find((el) => (el.innerText || '').trim().toLowerCase()
            .includes(needle.toLowerCase()));
          if (!hit) return false;
          hit.click();
          return true;
        }"""
        try:
            return bool(self.page.evaluate(script, text))
        except Exception:
            return False

    # -- rekaman API ------------------------------------------------------- #
    def captured(self, path_part: str = "") -> list[dict]:
        """Respons /api/v4/ yang sudah direkam halaman, terbaru di akhir."""
        try:
            entries = self.page.evaluate("() => window.__shopeeApi || []")
        except Exception:
            return []
        found = []
        for entry in entries or []:
            url = entry.get("url") or ""
            if path_part and path_part not in url:
                continue
            try:
                found.append({"url": url, "data": json.loads(entry.get("text") or "{}")})
            except ValueError:
                continue
        return found

    def clear_captured(self) -> None:
        try:
            self.page.evaluate("() => { if (window.__shopeeApi) window.__shopeeApi.length = 0; }")
        except Exception:
            pass

    # -- API --------------------------------------------------------------- #
    def _meta_for(self, path: str) -> dict[str, Any]:
        if path in self._headers:
            return self._headers[path]
        for known, meta in self._headers.items():
            if known.startswith(path) or path.startswith(known):
                return meta
        return next(iter(self._headers.values()), {})

    def replay(self, url: str, *, method: str = "GET", body: Optional[str] = None) -> dict:
        """Ulangi request API dengan header asli yang tertangkap."""
        meta = self._meta_for(_path(url))
        headers = {**DEFAULT_HEADERS, **(meta.get("headers") or {})}
        result = self.page.evaluate(
            _FETCH_JS, {"url": url, "headers": headers, "method": method or "GET", "body": body}
        )
        status = int(result.get("status") or 0)
        text = result.get("text") or ""
        if status != 200:
            raise ShopeeError(f"HTTP {status} saat mengulang {_path(url)}: {text[:200]}", status)
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise ShopeeError(f"Respons {_path(url)} bukan JSON.") from exc
        error = payload.get("error")
        if error:
            code = error.get("code") if isinstance(error, dict) else error
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise ShopeeError(
                f"Shopee menolak {_path(url)} (kode {code}): {message or 'tanpa pesan'}.", code
            )
        return payload


# --------------------------------------------------------------------------- #
# Login
# --------------------------------------------------------------------------- #

def login(
    *,
    user_data_dir: Optional[str] = None,
    real_chrome: bool = True,
    timeout_s: int = 600,
    stop_event: Optional[Any] = None,
) -> dict[str, Any]:
    """Buka browser tampak agar pengguna login ke Shopee; profil disimpan."""
    profile = pathlib.Path(user_data_dir or DEFAULT_PROFILE_DIR)
    profile.mkdir(parents=True, exist_ok=True)
    result: dict[str, Any] = {"ok": False, "message": ""}
    box: dict[str, Any] = {}

    def keep(page) -> None:
        box["page"] = page

    session = StealthySession(
        headless=False,
        real_chrome=real_chrome,
        user_data_dir=str(profile),
        locale="id-ID",
        timezone_id="Asia/Jakarta",
        timeout=60_000,
        load_dom=True,
        network_idle=False,
        retries=1,
    )
    try:
        session.start()
        session.fetch(BASE + "/", wait=4000, page_action=keep)
        page = box.get("page")
        if page is None:
            result["message"] = "Jendela browser tidak tersedia."
            return result
        for _ in range(max(1, timeout_s // 2)):
            if stop_event is not None and stop_event.is_set():
                result["message"] = "Login dihentikan."
                return result
            try:
                cookies = page.context.cookies()
            except Exception:
                result["message"] = "Jendela browser ditutup sebelum login selesai."
                return result
            if any(cookie.get("name") == SESSION_COOKIE and cookie.get("value")
                   for cookie in cookies):
                result["ok"] = True
                return result
            try:
                page.wait_for_timeout(2000)
            except Exception:
                result["message"] = "Jendela browser ditutup sebelum login selesai."
                return result
        result["message"] = (
            "Waktu login habis. Selesaikan verifikasi Shopee dan masuk dengan akunmu, "
            "lalu klik Login platform lagi."
        )
    except Exception as exc:  # noqa: BLE001
        result["message"] = f"Gagal membuka Shopee: {type(exc).__name__}: {exc}"
    finally:
        try:
            session.close()
        except Exception:
            pass
    return result
