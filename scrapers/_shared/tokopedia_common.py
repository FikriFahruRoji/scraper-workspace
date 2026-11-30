"""Perkakas bersama untuk sumber Tokopedia (produk & ulasan).

Tokopedia merender halaman lewat Next.js, tetapi daftar produk dan daftar
ulasan diambil dari endpoint GraphQL ``gql.tokopedia.com``. Request GraphQL
tersebut memakai header statis (``x-version``, ``x-source``, ``x-device``)
sehingga bisa diulang dari dalam halaman dengan cookie sesi yang sama. Modul
ini merekam request asli saat halaman dibuka, lalu memutar ulang request itu
dengan nomor halaman lain.

Halaman pencarian dan produk bisa dibaca tanpa login. Profil browser tetap
persisten agar cookie dan tantangan anti-bot tidak diulang dari nol.
"""
from __future__ import annotations

import json
import pathlib
import re
from typing import Any, Callable, Iterable, Optional
from urllib.parse import quote_plus, urlsplit

from scrapling.fetchers import StealthySession

BASE = "https://www.tokopedia.com"
GQL = "https://gql.tokopedia.com/graphql"
DEFAULT_PROFILE_DIR = pathlib.Path(__file__).resolve().parents[2] / "tokopedia" / "sessions" / "profile"

_SEARCH_OPS = ("searchproduct", "search_product")
_REVIEW_OPS = ("productreviewlist",)

# Header milik browser yang tidak boleh disalin ke fetch().
_SKIP_HEADERS = {
    "cookie", "host", "content-length", "connection", "accept-encoding", "user-agent",
    "sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest", "sec-ch-ua", "sec-ch-ua-mobile",
    "sec-ch-ua-platform", "accept-language", "referer", "origin", "priority",
}

_FETCH_JS = """async ({url, headers, body}) => {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 30000);
  try {
    const response = await fetch(url, {method: 'POST', headers, credentials: 'include',
      body: JSON.stringify(body), signal: controller.signal});
    return {status: response.status, text: await response.text()};
  } finally {
    clearTimeout(timer);
  }
}"""

_SLUG_ID_RE = re.compile(r"(\d{8,})")
_PRICE_RE = re.compile(r"Rp\s*([\d.]+)")
_DISCOUNT_RE = re.compile(r"(\d{1,2})\s*%")
_SOLD_WORD_RE = re.compile(r"(?:Terjual\s*([\d][\d.,]*)\s*(rb|jt|k|m)?)"
                           r"|(?:([\d][\d.,]*)\s*(rb|jt|k|m)?\s*terjual)", re.I)
_SOLD_BARE_RE = re.compile(r"^([\d][\d.,]*)\s*(rb|jt|k|m)?$", re.I)


class TokopediaError(RuntimeError):
    """Kegagalan GraphQL Tokopedia yang bisa dilaporkan ke pengguna apa adanya."""


# --------------------------------------------------------------------------- #
# Parsing & format
# --------------------------------------------------------------------------- #

def clean_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def product_key(value: str) -> str:
    """ID numerik terakhir pada URL produk, atau URL yang sudah dibersihkan."""
    parts = urlsplit(str(value or "").strip())
    path = parts.path.rstrip("/")
    numbers = _SLUG_ID_RE.findall(path.rsplit("/", 1)[-1])
    return numbers[-1] if numbers else path


def product_url(value: str) -> str:
    """URL produk tanpa parameter pelacakan (``extParam`` dan sejenisnya)."""
    parts = urlsplit(str(value or "").strip())
    if not parts.scheme:
        return str(value or "").strip()
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"


def parse_products(values: str | Iterable[str]) -> list[str]:
    """Parse banyak URL produk (satu per baris atau dipisah koma), tanpa duplikat."""
    chunks = re.split(r"[\n,;]+", values) if isinstance(values, str) else list(values)
    found: list[str] = []
    seen: set[str] = set()
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = urlsplit(chunk)
        if not parts.scheme and not chunk.startswith(BASE):
            raise ValueError(
                f"Tidak menemukan URL produk pada {chunk!r}. "
                "Tempel URL halaman produk Tokopedia, misalnya "
                "https://www.tokopedia.com/toko/nama-produk-1234567890."
            )
        url = product_url(chunk)
        if "/search" in urlsplit(url).path or not urlsplit(url).path.strip("/"):
            raise ValueError(f"URL {url!r} bukan halaman produk Tokopedia.")
        key = product_key(url)
        if key not in seen:
            seen.add(key)
            found.append(url)
    if not found:
        raise ValueError("Isi minimal satu URL produk Tokopedia.")
    return found


def search_url(keyword: str, page: int = 1) -> str:
    suffix = f"&page={page}" if page > 1 else ""
    return f"{BASE}/search?q={quote_plus(clean_text(keyword))}{suffix}"


def rupiah(text: Any) -> Optional[int]:
    """Ambil angka rupiah pertama dari teks; None bila tidak ada."""
    match = _PRICE_RE.search(str(text or ""))
    if not match:
        return None
    digits = re.sub(r"[^\d]", "", match.group(1))
    return int(digits) if digits else None


def sold_count(text: Any) -> int:
    raw = str(text or "").strip()
    if raw.isdigit():
        return int(raw)
    match = _SOLD_WORD_RE.search(raw)
    if match:
        value, unit = ((match.group(1), match.group(2)) if match.group(1)
                       else (match.group(3), match.group(4)))
    else:
        match = _SOLD_BARE_RE.match(raw)
        if not match:
            return 0
        value, unit = match.group(1), match.group(2)
    unit = (unit or "").lower()
    if unit and re.fullmatch(r"\d+[.,]\d{1,2}", value):
        value = value.replace(",", ".")
    else:
        value = value.replace(".", "").replace(",", ".")
    try:
        number = float(value)
    except ValueError:
        return 0
    return int(number * {"rb": 1_000, "k": 1_000, "jt": 1_000_000, "m": 1_000_000}.get(unit, 1))


def _count(value: Any) -> int:
    """Jumlah ulasan/terjual yang bisa berupa angka atau teks seperti ``1,2rb``."""
    value = _scalar(value)
    if isinstance(value, (int, float)):
        return int(value)
    return sold_count(value)


def discount_percent(text: Any) -> int:
    match = _DISCOUNT_RE.search(str(text or ""))
    value = int(match.group(1)) if match else 0
    return value if 1 <= value <= 99 else 0


def _first(data: dict, *keys, default=None):
    for key in keys:
        if key in data and data[key] not in (None, "", [], {}):
            return data[key]
    return default


def _scalar(value: Any) -> Any:
    """Ambil nilai skalar dari field yang kadang berbentuk objek (mis. harga)."""
    if isinstance(value, dict):
        return _first(value, "value", "text", "amount", "formatted", "price", default=None)
    return value


def _deep_get(data: Any, *names: str, default=None):
    """Ambil nilai pertama dari dict bersarang dengan salah satu nama kunci."""
    stack = [data]
    while stack:
        node = stack.pop(0)
        if isinstance(node, dict):
            for name in names:
                if name in node and node[name] not in (None, "", [], {}):
                    return node[name]
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return default


def normalize_product(item: dict, keyword: str) -> Optional[dict]:
    """Ubah satu entri GraphQL/DOM Tokopedia menjadi baris dataset."""
    for key in ("product", "productData", "productInfo", "productV5"):
        nested = item.get(key)
        if isinstance(nested, dict) and any(k in nested for k in ("name", "url", "price")):
            item = {**item, **nested}
            break
    shop = item.get("shop") if isinstance(item.get("shop"), dict) else {}
    url = _first(item, "productUrl", "url", "link") or ""
    name = clean_text(_first(item, "productName", "name", "title"))
    if not name or not url:
        return None
    price = _scalar(_first(item, "price", "priceText", "priceFormat"))
    price_data = item.get("price") if isinstance(item.get("price"), dict) else {}
    if isinstance(price, (int, float)):
        price = int(price)
    elif isinstance(price, str):
        price = rupiah(price)
    else:
        price_int = _scalar(_first(item, "priceInt", "priceValue", "price_number"))
        if isinstance(price_int, (int, float)):
            price = int(price_int)
        else:
            price = rupiah(price_int) if price_int else None
    original = _scalar(_first(item, "originalPrice", "priceBeforeDiscount", "slashPrice"))
    if not original and price_data:
        original = _scalar(price_data.get("original"))
    original = rupiah(original) if original else None
    discount = _scalar(_first(item, "discountPercentage", "discount", "discountPercent"))
    if not discount and price_data:
        discount = _scalar(price_data.get("discountPercentage"))
    try:
        discount = int(discount or 0)
    except (TypeError, ValueError):
        discount = discount_percent(discount)
    if not discount and original and price and original > price:
        discount = round((original - price) * 100 / original)
    rating = _scalar(_first(item, "ratingAverage", "rating", "productRating"))
    try:
        rating = round(float(rating or 0), 2)
    except (TypeError, ValueError):
        rating = 0.0
    sold = _scalar(_first(item, "soldCount", "countSold", "sold", "totalSold"))
    sold = int(sold) if isinstance(sold, (int, float)) else sold_count(sold)
    if not sold:
        labels = item.get("labelGroups") if isinstance(item.get("labelGroups"), list) else []
        sold = sold_count(" | ".join(str(entry.get("title") or "") for entry in labels
                                     if isinstance(entry, dict)))
    image = _deep_get(item, "imageUrl", "image", "thumbnail", default="")
    if isinstance(image, dict):
        image = _first(image, "url", "imageUrl", "thumbnail", default="")
    return {
        "nama_produk": name,
        "harga": price,
        "harga_min": price,
        "harga_max": price,
        "harga_sebelum_diskon": original,
        "diskon_persen": discount,
        "rating": rating,
        "jumlah_ulasan": _count(_first(item, "ratingCount", "countReview", "reviewCount")),
        "terjual": sold,
        "toko": clean_text(_first(item, "shopName", default=shop.get("name"))),
        "lokasi_toko": clean_text(_first(item, "city", "shopCity", default=shop.get("city"))),
        "id_produk": product_key(url),
        "url_produk": product_url(url),
        "gambar": image or "",
        "kata_kunci": keyword,
    }


def normalize_review(item: dict, *, product: str, shop: str, url: str) -> dict:
    """Ubah satu entri GraphQL ulasan Tokopedia menjadi baris dataset."""
    user = item.get("user") if isinstance(item.get("user"), dict) else {}
    reply = (item.get("reviewReply") if isinstance(item.get("reviewReply"), dict)
             else item.get("reviewResponse") if isinstance(item.get("reviewResponse"), dict) else {})
    stats = item.get("stats") if isinstance(item.get("stats"), dict) else {}
    images, videos = [], []
    for key, target in (("imageAttachment", images), ("imageAttachments", images),
                        ("videoAttachment", videos), ("videoAttachments", videos)):
        for entry in item.get(key) or []:
            if isinstance(entry, dict):
                link = _first(entry, "imageUrl", "videoUrl", "url", "s3Url")
            else:
                link = entry
            if link:
                target.append(str(link))
    timestamp = _first(item, "reviewCreateTimestamp")
    created = clean_text(_first(item, "reviewCreateTime"))
    if created.isdigit() and len(created) >= 9:
        timestamp = int(created)
        created = ""
    date = created[:10]
    if not date and timestamp:
        from datetime import datetime
        try:
            moment = datetime.fromtimestamp(int(timestamp))
            date = moment.strftime("%Y-%m-%d")
            created = moment.isoformat(timespec="seconds")
        except (TypeError, ValueError, OSError, OverflowError):
            date = ""
    waktu = created if len(created) > 10 else ""
    return {
        "id_ulasan": str(_first(item, "feedbackID", "id", default="")),
        "nama": clean_text(_first(item, "userName", "user_name", "name",
                                   default=user.get("fullName") or user.get("name") or user.get("userName")))
                or ("Pembeli" if item.get("isAnonymous") else "Pengguna"),
        "rating": int(_first(item, "productRating", "rating", default=0) or 0),
        "tanggal": date,
        "waktu": waktu,
        "ulasan": clean_text(_first(item, "message", "reviewText", "content")),
        "variasi": clean_text(_first(item, "variantName", "variant")),
        "foto": " | ".join(dict.fromkeys(images)),
        "video": " | ".join(dict.fromkeys(videos)),
        "berguna": int(_first(item, "likeCount", default=_first(stats, "likeCount", default=0)) or 0),
        "balasan_penjual": clean_text(_first(reply, "message", default=_first(item, "replyMessage"))),
        "tanggal_balasan": clean_text(_first(reply, "createTime")),
        "produk": product,
        "toko": shop,
        "url_produk": url,
    }


# --------------------------------------------------------------------------- #
# Sesi browser
# --------------------------------------------------------------------------- #

class TokopediaSession:
    """Satu browser stealth dengan profil persisten plus perekam request GraphQL."""

    def __init__(self, user_data_dir: Optional[str] = None, *, headless: bool = True,
                 real_chrome: bool = False, timeout: int = 45_000,
                 log_cb: Optional[Callable[[str], None]] = None):
        self._log = log_cb or (lambda _message: None)
        self._page = None
        self._started = False
        self._operations: dict[str, dict] = {}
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
    def __enter__(self) -> "TokopediaSession":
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
        """Daftarkan perekam request sekali per halaman."""
        try:
            page.on("request", self._remember)
        except Exception:
            pass

    @property
    def page(self):
        if self._page is None:
            raise TokopediaError("Halaman browser Tokopedia belum terbuka.")
        return self._page

    def open(self, url: str, wait: int = 6000, attempts: int = 2):
        if not self._started:
            self._session.start()
            self._started = True
        last = None
        for attempt in range(1, attempts + 1):
            try:
                return self._session.fetch(url, wait=wait, page_action=self._keep)
            except Exception as exc:  # noqa: BLE001 - koneksi bisa berpindah jaringan
                last = exc
                if attempt < attempts:
                    self._log(f"Koneksi ke Tokopedia terputus; mencoba lagi ({attempt}/{attempts - 1})…")
                    try:
                        self.page.wait_for_timeout(1500 * attempt)
                    except Exception:
                        pass
        raise last

    def _keep(self, page) -> None:
        self._page = page

    def _remember(self, request) -> None:
        try:
            if "/graphql/" not in request.url:
                return
            raw = request.post_data or ""
            payload = json.loads(raw)
            if not isinstance(payload, list) or not payload:
                return
            operation = str(payload[0].get("operationName") or "")
            if not operation:
                return
            self._operations[operation.lower()] = {
                "operation": operation,
                "url": request.url,
                "headers": {key: value for key, value in dict(request.headers).items()
                            if key.lower() not in _SKIP_HEADERS},
                "body": payload,
            }
        except Exception:
            return

    def operation(self, needle: str) -> Optional[dict]:
        """Request GraphQL terakhir yang nama operasinya memuat `needle`."""
        needle = needle.lower()
        for name, meta in reversed(list(self._operations.items())):
            if needle in name:
                return meta
        return None

    def replay(self, meta: dict, patch: Optional[dict] = None) -> dict:
        """Putar ulang request GraphQL yang terekam dengan variabel yang diubah."""
        payload = json.loads(json.dumps(meta["body"]))
        if patch:
            for entry in payload:
                entry.setdefault("variables", {}).update(patch)
        url = meta.get("url") or f"{GQL}/{meta['operation']}"
        headers = {**meta["headers"], "content-type": "application/json"}
        try:
            result = self.page.evaluate(_FETCH_JS, {"url": url, "headers": headers, "body": payload})
        except Exception:
            # Sebagian sesi menolak fetch dari dalam halaman; pakai konteks request
            # browser yang tetap membawa cookie dan header yang sama.
            response = self.page.request.post(url, headers=headers, data=json.dumps(payload),
                                              timeout=45_000)
            result = {"status": response.status, "text": response.text()}
        status = int(result.get("status") or 0)
        text = result.get("text") or ""
        if status != 200:
            raise TokopediaError(f"HTTP {status} saat meminta data Tokopedia: {text[:200]}", status)
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise TokopediaError("Respons Tokopedia bukan JSON.") from exc
        errors = []
        for entry in data if isinstance(data, list) else [data]:
            errors.extend(entry.get("errors") or [])
        if errors:
            message = errors[0].get("message") if isinstance(errors[0], dict) else str(errors[0])
            raise TokopediaError(f"Tokopedia menolak permintaan: {message}")
        return data

    # -- pencarian & ulasan ------------------------------------------------ #
    def search_meta(self, keyword: str, *, wait: int = 7000) -> dict:
        """Buka halaman pencarian lalu kembalikan request GraphQL produknya."""
        self._operations.clear()  # jangan pakai request dari halaman sebelumnya
        self.open(search_url(keyword), wait=wait)
        for _ in range(10):
            meta = next((self.operation(name) for name in _SEARCH_OPS if self.operation(name)), None)
            if meta:
                return meta
            self.page.wait_for_timeout(800)
        raise TokopediaError(
            "Halaman pencarian Tokopedia tidak mengirim data produk. "
            "Coba lagi, atau pakai kata kunci lain."
        )

    def review_meta(self, url: str, *, wait: int = 7000) -> dict:
        """Buka produk, gulir ke ulasan, dan kembalikan request GraphQL ulasannya."""
        self._operations.clear()  # ulasan produk sebelumnya tidak boleh terpakai
        self.open(url, wait=wait)
        self.page.evaluate(
            """() => { const el = document.querySelector('[data-testid=review]');
               if (el) el.scrollIntoView(); else window.scrollTo(0, document.body.scrollHeight); }"""
        )
        for step in range(12):
            meta = next((self.operation(name) for name in _REVIEW_OPS if self.operation(name)), None)
            if meta:
                return meta
            self.page.evaluate("() => window.scrollBy(0, 900)")
            self.page.wait_for_timeout(900)
        raise TokopediaError(
            "Ulasan produk ini tidak termuat. Pastikan URL benar dan produk masih tersedia."
        )
