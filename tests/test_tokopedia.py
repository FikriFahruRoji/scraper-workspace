"""Unit tests for the Tokopedia product and review scrapers (no browser, no network)."""
import pytest

from workspace_app import sources


@pytest.fixture(scope="module")
def produk():
    return sources.load("tokopedia_produk")


@pytest.fixture(scope="module")
def ulasan():
    return sources.load("tokopedia_ulasan")


def test_product_urls_are_cleaned_and_deduplicated(ulasan):
    raw = ("https://www.tokopedia.com/toko/sepatu-123456789?extParam=ivf%3Dfalse\n"
           "https://www.tokopedia.com/toko/sepatu-123456789, https://www.tokopedia.com/toko/lain-987654321")
    urls = ulasan.parse_products(raw)
    assert urls == ["https://www.tokopedia.com/toko/sepatu-123456789",
                    "https://www.tokopedia.com/toko/lain-987654321"]
    with pytest.raises(ValueError, match="bukan halaman produk"):
        ulasan.parse_products("https://www.tokopedia.com/search?q=sepatu")
    with pytest.raises(ValueError, match="minimal satu"):
        ulasan.parse_products(" , \n")


def test_price_helpers(produk):
    assert produk.rupiah("Rp1.234.500") == 1_234_500
    assert produk.rupiah("tanpa harga") is None
    assert produk.sold_count("Terjual 1,2RB") == 1200
    assert produk.sold_count("Terjual 3,4JT") == 3_400_000
    assert produk.sold_count("belum terjual") == 0
    assert produk.discount_percent("Hemat 25%") == 25
    assert produk.discount_percent("100%") == 0  # not a discount badge


def test_graphql_product_becomes_a_row(produk):
    item = {
        "name": "Sepatu Sneakers Pria",
        "url": "https://www.tokopedia.com/toko/sepatu-123456789?extParam=ivf%3Dfalse",
        "price": "Rp150.000",
        "originalPrice": "Rp200.000",
        "ratingAverage": 4.9,
        "countSold": 1200,
        "countReview": 87,
        "shop": {"name": "Toko Sepatu", "city": "Kota Bandung"},
        "imageUrl": "https://images.tokopedia.net/img/abc.jpg",
    }
    row = produk.normalize_product(item, "sepatu")
    assert row["nama_produk"] == "Sepatu Sneakers Pria"
    assert row["harga"] == 150_000 and row["harga_sebelum_diskon"] == 200_000
    assert row["diskon_persen"] == 25 and row["rating"] == 4.9
    assert row["terjual"] == 1200 and row["jumlah_ulasan"] == 87
    assert row["toko"] == "Toko Sepatu" and row["lokasi_toko"] == "Kota Bandung"
    assert row["id_produk"] == "123456789"
    assert row["url_produk"] == "https://www.tokopedia.com/toko/sepatu-123456789"
    assert row["kata_kunci"] == "sepatu"
    assert produk.normalize_product({"name": "tanpa URL"}, "x") is None


def test_price_sorting_puts_unknown_prices_last(produk):
    rows = [{"harga": 9000}, {"harga": None}, {"harga": 1000}]
    assert [row["harga"] for row in produk._sort(rows, "harga_rendah")] == [1000, 9000, None]
    assert [row["harga"] for row in produk._sort(rows, "harga_tinggi")][:2] == [9000, 1000]


def test_searchproductv5_nested_fields_are_read(produk):
    item = {
        "id": "100465350443",
        "name": "Sepatu Slip On",
        "url": "https://www.tokopedia.com/toko/sepatu-slip-on-1730730078758077451?extParam=ivf%3Dfalse",
        "price": {"text": "Rp101.000", "number": 101000, "original": "Rp126.000",
                  "discountPercentage": 0},
        "shop": {"name": "Dika Shop", "city": "Kab. Kudus"},
        "mediaURL": {"image": "https://images.tokopedia.net/x.jpg"},
        "labelGroups": [{"title": "1 terjual"}, {"title": "20%"}],
        "rating": "",
    }
    row = produk.normalize_product(item, "sepatu")
    assert row["harga"] == 101_000 and row["harga_sebelum_diskon"] == 126_000
    assert row["diskon_persen"] == 20 and row["terjual"] == 1
    assert row["gambar"] == "https://images.tokopedia.net/x.jpg"
    assert row["rating"] == 0.0 and row["toko"] == "Dika Shop"


def test_product_list_ignores_label_groups(produk):
    item = {
        "name": "Sepatu", "url": "https://www.tokopedia.com/toko/sepatu-123456789",
        "price": {"text": "Rp10.000"}, "shop": {"name": "Toko"},
        "labelGroups": [{"title": f"label {n}", "url": f"https://example.com/{n}"} for n in range(5)],
    }
    payload = [{"data": {"searchProductV5": {"data": {"products": [item]}}}}]
    assert produk._items(payload) == [item]


def test_search_pagination_moves_start_but_keeps_page_one(produk):
    meta = {"body": [{"variables": {"params": "q=sepatu&page=1&rows=60&start=0"}}]}
    assert produk._page_patch(meta, 1) == {"params": "q=sepatu&page=1&rows=60&start=0"}
    assert produk._page_patch(meta, 3) == {"params": "q=sepatu&page=1&rows=60&start=120"}


def test_graphql_review_becomes_a_row(ulasan):
    item = {
        "id": "987654",
        "message": "Barang bagus, pengiriman cepat",
        "productRating": 5,
        "variantName": "Merah, 42",
        "reviewCreateTime": "1767310500",  # Tokopedia sends epoch seconds as text
        "reviewCreateTimestamp": "5 bulan lalu",
        "user": {"fullName": "Budi"},
        "imageAttachments": [{"imageUrl": "https://images.tokopedia.net/review.jpg"}],
        "videoAttachments": [{"videoUrl": "https://v16-tkp-vod.tokopedia.net/review.mp4"}],
        "reviewResponse": {"message": "Terima kasih kak", "createTime": "2026-01-03 09:00:00"},
        "likeCount": 3,
    }
    row = ulasan.normalize_review(item, product="Sepatu", shop="Toko Sepatu",
                                  url="https://www.tokopedia.com/toko/sepatu-123456789")
    assert row["id_ulasan"] == "987654" and row["nama"] == "Budi"
    assert row["rating"] == 5 and row["tanggal"] == "2026-01-02"
    assert row["ulasan"] == "Barang bagus, pengiriman cepat" and row["variasi"] == "Merah, 42"
    assert row["foto"] == "https://images.tokopedia.net/review.jpg"
    assert row["video"] == "https://v16-tkp-vod.tokopedia.net/review.mp4"
    assert row["berguna"] == 3 and row["balasan_penjual"] == "Terima kasih kak"
    assert row["produk"] == "Sepatu" and row["toko"] == "Toko Sepatu"


def test_anonymous_review_without_a_name_is_labelled(ulasan):
    row = ulasan.normalize_review({"id": "1", "message": "ok", "isAnonymous": True},
                                  product="P", shop="S", url="https://www.tokopedia.com/t/p-123456789")
    assert row["nama"] == "Pembeli" and row["tanggal"] == ""


def test_tokopedia_sources_share_one_browser_profile(tmp_path):
    from workspace_app.jobs import JobManager
    manager = JobManager(tmp_path)
    try:
        assert manager.profile("tokopedia_produk") == manager.profile("tokopedia_ulasan")
        assert manager.profile("shopee_produk") != manager.profile("tokopedia_produk")
    finally:
        manager.delete()
