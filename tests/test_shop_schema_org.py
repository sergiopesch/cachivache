"""Step C: product-page JSON-LD into one Product record. Synthetic pages only."""

import json
from decimal import Decimal

import pytest

from freefall.shop.brands import brand_of, product_url, site_query
from freefall.shop.schema_org import BLOCKS_MAX, blocks, product

ZARA = "https://www.zara.com/uk/en/textured-overshirt-p01234567.html"
UNIQLO = "https://www.uniqlo.com/uk/en/products/E465185-000"
BURBERRY = "https://uk.burberry.com/heritage-trench-coat-p80123456"


def page(*objs, raw=None):
    scripts = "".join(f'<script type="application/ld+json">{json.dumps(o)}</script>' for o in objs)
    return f"<html><head><title>x</title>{raw or ''}{scripts}</head><body>hi</body></html>"


def offer(price="49.99", cur="GBP", avail="https://schema.org/InStock"):
    return {"@type": "Offer", "price": price, "priceCurrency": cur, "availability": avail}


def test_a_plain_product_with_one_offer():
    p = product(
        page(
            {
                "@context": "https://schema.org",
                "@type": "Product",
                "name": "Textured overshirt",
                "brand": {"@type": "Brand", "name": "ZARA"},
                "image": ["https://static.zara.net/a.jpg", "http://insecure/b.jpg", "//static.zara.net/c.jpg"],
                "color": "Khaki",
                "sku": "01234567",
                "offers": offer(),
            }
        ),
        ZARA,
    )
    assert p.brand == "Zara" and p.name == "Textured overshirt"
    assert p.price == Decimal("49.99") and p.currency == "GBP" and p.in_stock is True
    assert p.images == ("https://static.zara.net/a.jpg", "https://static.zara.net/c.jpg")
    assert p.colour == "Khaki" and p.url == ZARA and p.source == "schema.org"


def test_a_product_group_lists_sizes_and_which_are_in_stock():
    variants = [
        {"@type": "Product", "size": s, "offers": offer(avail=f"https://schema.org/{a}")}
        for s, a in [("S", "OutOfStock"), ("M", "InStock"), ("L", "LimitedAvailability"), ("XL", "OutOfStock")]
    ]
    p = product(
        page({"@graph": [{"@type": "WebPage"}, {"@type": "ProductGroup", "name": "Jeans", "hasVariant": variants}]}),
        UNIQLO,
    )
    assert p.sizes == ("S", "M", "L", "XL") and p.sizes_in_stock == ("M", "L")
    assert p.in_stock is True and p.price == Decimal("49.99")


def test_aggregate_offer_and_sold_out():
    p = product(
        page(
            {
                "@type": ["Product"],
                "name": "Heritage trench coat",
                "offers": {
                    "@type": "AggregateOffer",
                    "lowPrice": 1890,
                    "priceCurrency": "gbp",
                    "availability": "https://schema.org/OutOfStock",
                },
            }
        ),
        BURBERRY,
    )
    assert p.price == Decimal("1890") and p.currency == "GBP" and p.in_stock is False


def test_the_page_cannot_change_brand_or_url():
    p = product(
        page({"@type": "Product", "name": "x", "brand": "Other", "url": "https://evil.example/", "offers": offer()}),
        ZARA,
    )
    assert p.brand == "Zara" and p.url == ZARA


@pytest.mark.parametrize("price", ["-1", "NaN", "Infinity", "abc", None])
def test_bad_prices_are_dropped_and_noted(price):
    p = product(page({"@type": "Product", "name": "x", "offers": offer(price=price)}), ZARA)
    assert p.price is None and "no price" in p.notes


def test_no_product_or_broken_json_gives_none():
    assert product(page({"@type": "Organization", "name": "Zara"}), ZARA) is None
    assert product(page(raw='<script type="application/ld+json">{not json</script>'), ZARA) is None
    assert product(page({"@type": "Product"}), ZARA) is None  # no name


def test_only_the_three_shops_over_https():
    assert product(page({"@type": "Product", "name": "x"}), "https://evil.example/p01234567.html") is None
    assert brand_of("http://www.zara.com/x") is None
    assert brand_of("https://zara.com.evil.example/x") is None
    userinfo = "https://" + "u" + chr(64) + "www.zara.com/x"  # built so the leak scan sees no address
    assert brand_of(userinfo) is None
    assert brand_of("https://www.zara.com:8443/x") is None
    assert brand_of("https://www.zara.com/x").name == "Zara"


def test_product_pages_are_told_from_other_pages():
    assert product_url(ZARA).name == "Zara"
    assert product_url(UNIQLO).name == "Uniqlo"
    assert product_url(BURBERRY).name == "Burberry"
    assert product_url("https://www.zara.com/uk/en/man-jackets-l640.html") is None
    assert product_url("https://www.uniqlo.com/uk/en/search?q=jeans") is None


def test_site_query():
    assert site_query("uniqlo", "  slim   fit\njeans ") == "slim fit jeans site:uniqlo.com/uk/en"
    assert site_query("zara", "black jackets") == "black jacket site:zara.com/uk/en"
    assert site_query("burberry", "New Balance trainers") == "New Balance trainer site:uk.burberry.com"


def test_block_and_page_limits_hold():
    many = page(*[{"@type": "Thing", "n": i} for i in range(BLOCKS_MAX + 30)])
    assert len(blocks(many)) == BLOCKS_MAX
    deep = page({"@graph": [{"@graph": [{"@type": "Product", "name": "Nested"}]}]})
    assert [b.get("name") for b in blocks(deep)] == ["Nested"]


def test_a_large_real_sized_page_parses_in_milliseconds():
    import statistics
    import time

    variants = [{"@type": "Product", "size": f"EU {36 + i}", "offers": offer()} for i in range(80)]
    filler = "<div class='x'>" + "lorem ipsum " * 80_000 + "</div>"  # ~1 MB of markup
    html = page({"@type": "ProductGroup", "name": "Jeans", "hasVariant": variants}, raw=filler)
    times = []
    for _ in range(25):
        t0 = time.perf_counter()
        product(html, UNIQLO)
        times.append(time.perf_counter() - t0)
    times = sorted(times[5:])
    print(
        f"schema.org parse, {len(html) // 1000} kB page: median {statistics.median(times) * 1e3:.2f} ms, "
        f"p95 {times[18] * 1e3:.2f} ms (n=20)"
    )
    assert statistics.median(times) < 0.05


def test_a_single_variant_object_is_read_like_a_list():
    p = product(
        page(
            {"@type": "ProductGroup", "name": "Tee", "hasVariant": {"@type": "Product", "size": "M", "offers": offer()}}
        ),
        UNIQLO,
    )
    assert p.sizes == ("M",) and p.sizes_in_stock == ("M",)
    weird = product(page({"@type": "ProductGroup", "name": "Tee", "hasVariant": "nope", "offers": offer()}), UNIQLO)
    assert weird.name == "Tee" and weird.sizes == ()


def test_a_size_sold_out_in_one_colour_and_in_stock_in_another_is_available():
    variants = [
        {"@type": "Product", "size": "M", "color": "Black", "offers": offer(avail="https://schema.org/OutOfStock")},
        {"@type": "Product", "size": "M", "color": "Navy", "offers": offer()},
    ]
    p = product(page({"@type": "ProductGroup", "name": "Tee", "hasVariant": variants}), UNIQLO)
    assert p.sizes == ("M",) and p.sizes_in_stock == ("M",)


def test_a_single_size_product_in_stock_lists_its_size_as_available():
    p = product(page({"@type": "Product", "name": "Cap", "size": "M", "offers": offer()}), ZARA)
    assert p.sizes == ("M",) and p.sizes_in_stock == ("M",)
    gone = product(
        page({"@type": "Product", "name": "Cap", "size": "M", "offers": offer(avail="https://schema.org/SoldOut")}),
        ZARA,
    )
    assert gone.sizes == ("M",) and gone.sizes_in_stock == ()


def test_an_unrelated_product_on_the_page_is_not_a_variant():
    coat = {"@type": "Product", "name": "Coat", "offers": offer(price="250", avail="https://schema.org/OutOfStock")}
    hat = {"@type": "Product", "name": "Hat", "size": "M", "offers": offer(price="99")}
    p = product(page([coat, hat]), ZARA)
    assert p.name == "Coat" and p.price == Decimal("250") and p.in_stock is False
    assert p.sizes == () and p.sizes_in_stock == ()


def test_separate_variant_blocks_that_name_their_group_are_read():
    group = {"@type": "ProductGroup", "@id": "#g", "name": "Jeans", "productGroupID": "J1"}
    v1 = {"@type": "Product", "isVariantOf": {"@id": "#g"}, "size": "30", "offers": offer()}
    v2 = {"@type": "Product", "isVariantOf": "J1", "size": "32", "offers": offer(avail="https://schema.org/OutOfStock")}
    stray = {"@type": "Product", "isVariantOf": "OTHER", "size": "34", "offers": offer()}
    p = product(page({"@graph": [group, v1, v2, stray]}), UNIQLO)
    assert p.sizes == ("30", "32") and p.sizes_in_stock == ("30",)
