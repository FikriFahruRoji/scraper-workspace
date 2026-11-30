"""Unit tests for the Shopee product and review scrapers (no browser, no network)."""
import pytest

from workspace_app import sources


@pytest.fixture(scope="module")
def produk():
    return sources.load("shopee_produk")


@pytest.fixture(scope="module")
def ulasan():
    return sources.load("shopee_ulasan")


def test_product_url_variants_are_parsed(produk):
    parse = produk.parse_product
    assert parse("https://shopee.co.id/Sepatu-Pria-i.123456.789012") == (123456, 789012)
    assert parse("https://shopee.co.id/product/123456/789012?smtt=0") == (123456, 789012)
    assert parse("https://shopee.co.id/anything?shopid=111&itemid=222") == (111, 222)
    assert parse(" 111.222 ") == (111, 222)
    with pytest.raises(ValueError, match="shopid/itemid"):
        parse("https://shopee.co.id/toko-sepatu")


def test_many_urls_are_deduplicated(ulasan):
    urls = "https://shopee.co.id/A-i.1.2\nhttps://shopee.co.id/A-i.1.2, 3.4;5.6\n"
    assert ulasan.parse_products(urls) == [(1, 2), (3, 4), (5, 6)]
    with pytest.raises(ValueError, match="minimal satu URL"):
        ulasan.parse_products("\n , ")


def test_sold_counts_and_rupiah_units(produk):
    assert produk._sold("1,2RB Terjual") == 1200
    assert produk._sold("3,4JT Terjual") == 3_400_000
    assert produk._sold("Terjual 10") == 0  # Shopee's card puts the number before the word
    assert produk._to_int("150.000") == 150000
    assert produk._to_int("") is None


def test_search_card_becomes_a_product_row(produk):
    card = {
        "href": "https://shopee.co.id/Sepatu-Sneakers-Pria-i.123456.789012",
        "label": "View product: Sepatu Sneakers Pria",
        "text": "Sepatu Sneakers Pria\nRp150.000\n-Rp50.000\n-25%\n1,2RB Terjual",
        "image": "https://down-id.img.susercontent.com/file/abc",
    }
    row = produk._from_card(card, "sepatu")
    assert row["nama_produk"] == "Sepatu Sneakers Pria"
    assert (row["shop_id"], row["item_id"]) == (123456, 789012)
    assert row["harga"] == 150_000 and row["diskon_persen"] == 25 and row["terjual"] == 1200
    assert row["url_produk"] == "https://shopee.co.id/product/123456/789012"
    assert row["kata_kunci"] == "sepatu"
    assert produk._from_card({"href": "https://shopee.co.id/toko"}, "x") is None


def test_price_sorting_puts_unknown_prices_last(produk):
    rows = [{"harga": 9000}, {"harga": None}, {"harga": 1000}]
    assert [row["harga"] for row in produk._sort(rows, "harga_rendah")] == [1000, 9000, None]
    assert [row["harga"] for row in produk._sort(rows, "harga_tinggi")][:2] == [9000, 1000]


def test_review_dom_text_becomes_a_row(ulasan):
    raw = {
        "id": "100359662633",
        "user": "",
        "stars": 5,
        "media": ["https://down-id.img.susercontent.com/file/a", "https://down-id.img.susercontent.com/file/a"],
        "text": "a*****d\n2026-06-11 11:14 | Variasi: White,42\n"
                "Kualitas: original adidas made in china\nCocok Untuk: acara apa saja\n0:15\n5",
    }
    row = ulasan._parse_review(raw, product="Sepatu", shop="Toko Sepatu", shopid=270510657, itemid=27524092823)
    assert row["id_ulasan"] == "100359662633" and row["nama"] == "a*****d"
    assert row["rating"] == 5 and row["tanggal"] == "2026-06-11" and row["waktu"] == "2026-06-11T11:14:00"
    assert row["variasi"] == "White,42"
    assert row["ulasan"] == "Kualitas: original adidas made in china Cocok Untuk: acara apa saja 0:15"
    assert row["foto"] == "https://down-id.img.susercontent.com/file/a"  # duplicates collapse
    assert row["berguna"] == 5 and row["produk"] == "Sepatu" and row["toko"] == "Toko Sepatu"
    assert row["url_produk"].endswith("/product/270510657/27524092823")


def test_seller_reply_is_split_from_the_comment(ulasan):
    raw = {"id": "9", "user": "budi", "stars": 4,
           "text": "budi\n2026-06-10 10:00 | Variasi: Merah\nBarang bagus\n3\n"
                   "Balasan Penjual: Terima kasih kak"}
    row = ulasan._parse_review(raw, product="P", shop="S", shopid=1, itemid=2)
    assert row["ulasan"] == "Barang bagus" and row["berguna"] == 3
    assert row["balasan_penjual"] == "Terima kasih kak" and row["rating"] == 4


def test_shopee_sources_share_one_browser_profile(tmp_path):
    from workspace_app.jobs import JobManager
    manager = JobManager(tmp_path)
    try:
        assert manager.profile("shopee_produk") == manager.profile("shopee_ulasan")
        assert manager.profile("shopee_produk").name == "shopee"
    finally:
        manager.delete()
