import html as html_lib
import json
import re
from typing import Any, Dict, List, Optional
from scrapy import Selector

from amazon.settings import IGNORED_BRANDS

ASIN_RE = re.compile(r"/(?:dp|gp/product)/([A-Za-z0-9]{10})", re.IGNORECASE)
BIDI_RE = re.compile(r"[\u200e\u200f\u202a-\u202e]")
PRICE_RE = re.compile(r"(\d[\d,]*\.?\d*)")

SELLING_PRICE_SELECTORS = (
    ".apex-pricetopay-accessibility-label::text",
    "#corePriceDisplay_desktop_feature_div span.apex-pricetopay-value span[aria-hidden='true']::text",
    "#corePriceDisplay_desktop_feature_div span.a-price .a-offscreen::text",
    "#corePrice_feature_div span.a-price .a-offscreen::text",
    "#priceblock_ourprice::text",
)

BASIS_PRICE_SELECTORS = (
    "#corePriceDisplay_desktop_feature_div span.apex-basisprice-value .a-offscreen::text",
    "#corePriceDisplay_desktop_feature_div .centralizedApexBasisPriceCSS .a-offscreen::text",
    "#corePriceDisplay_desktop_feature_div span.apex-basisprice-value::text",
    "#priceblock_listprice::text",
)


def _clean_text(text: Optional[str]) -> str:
    if not text:
        return ""
    cleaned = html_lib.unescape(text).replace("\xa0", " ")
    cleaned = BIDI_RE.sub("", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def extract_asin(url: str) -> Optional[str]:
    if not url:
        return None
    match = ASIN_RE.search(url)
    return match.group(1).upper() if match else None


def parse_price(raw: Optional[str]) -> Optional[float]:
    if raw is None:
        return None
    text = html_lib.unescape(str(raw)).replace("\xa0", " ").replace("&nbsp;", " ").strip()
    if not text:
        return None
    match = PRICE_RE.search(text)
    if not match:
        return None
    numeric_str = match.group(1).replace(",", "")
    try:
        value = float(numeric_str)
        return value if value > 0 else None
    except ValueError:
        return None


def _first_price(sel: Selector, selectors: tuple[str, ...]) -> Optional[float]:
    for css in selectors:
        for raw in sel.css(css).getall():
            val = parse_price(raw)
            if val is not None:
                return val
    return None


def _extract_specs(sel: Selector) -> Dict[str, str]:
    specs: Dict[str, str] = {}

    for row in sel.css(
        "#productDetails_techSpec_section_1 tr, "
        "#productDetails_detailBullets_sections1 tr, "
        "#productDetails_db_sections tr"
    ):
        key = _clean_text(" ".join(row.css("th::text").getall())).rstrip(":").strip()
        val = _clean_text(" ".join(row.css("td ::text").getall()))
        if key and val:
            specs[key] = val

    for li in sel.css("#detailBullets_feature_div li"):
        bold = _clean_text(" ".join(li.css("span.a-text-bold::text").getall())).rstrip(":").strip()
        if bold:
            spans = li.css("span.a-list-item > span:not(.a-text-bold) ::text").getall()
            val = _clean_text(" ".join(spans))
            if not val:
                full = _clean_text(" ".join(li.css(" ::text").getall()))
                if ":" in full:
                    val = full.split(":", 1)[1].strip()
            if val:
                specs[bold] = val

    return specs


def _extract_brand(sel: Selector, specs: Dict[str, str]) -> Optional[str]:
    raw_brand = _clean_text(sel.css("#bylineInfo::text").get())
    if not raw_brand:
        raw_brand = _clean_text(sel.css("#bylineInfo a::text").get())

    if raw_brand:
        cleaned = re.sub(r"^(?:Visit\s+the\s+|Brand:\s*)", "", raw_brand, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+Store$", "", cleaned, flags=re.IGNORECASE).strip()
        if cleaned and cleaned.lower() not in IGNORED_BRANDS:
            return cleaned

    for key in ("Brand", "Brand Name", "Manufacturer"):
        val = specs.get(key)
        if val and val.lower() not in IGNORED_BRANDS:
            return val

    return None


def _extract_availability(sel: Selector) -> tuple[Optional[str], bool]:
    avail_text = _clean_text(" ".join(sel.css("#availability ::text").getall()))
    has_buy_button = bool(sel.css("#add-to-cart-button, #buy-now-button"))
    has_oos_box = bool(sel.css("#outOfStock"))

    lower = avail_text.lower()
    explicitly_unavailable = "currently unavailable" in lower or "out of stock" in lower

    if has_buy_button and not explicitly_unavailable:
        is_buyable = True
    elif has_oos_box or explicitly_unavailable:
        is_buyable = False
    elif "in stock" in lower or "only " in lower:
        is_buyable = True
    else:
        is_buyable = False

    return (avail_text or None), is_buyable


def _extract_seller_name(sel: Selector) -> Optional[str]:
    candidates = [
        _clean_text(sel.css("#sellerProfileTriggerId::text").get()),
        _clean_text(" ".join(sel.css('#tabular-buybox div[tabular-attribute-name="Sold by"] .tabular-buybox-text ::text').getall())),
        _clean_text(" ".join(sel.css("#merchantInfoFeature_feature_div ::text").getall())),
        _clean_text(" ".join(sel.css("#merchant-info ::text").getall())),
    ]
    for raw in candidates:
        if not raw:
            continue
        cleaned = re.sub(r"^(?:Ships from and sold by|Sold by)\s+", "", raw, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+and\s+Fulfilled\s+by\s+.*$", "", cleaned, flags=re.IGNORECASE)
        cleaned = cleaned.rstrip(".").strip()
        if cleaned:
            return cleaned
    return None


def _extract_images(sel: Selector) -> List[str]:
    urls: List[str] = []
    seen = set()

    def _add(u: Optional[str]) -> None:
        if u and u.startswith("http") and u not in seen:
            seen.add(u)
            urls.append(u)

    _add(sel.css("#landingImage::attr(data-old-hires)").get())

    dynamic_raw = sel.css("#landingImage::attr(data-a-dynamic-image)").get()
    if dynamic_raw:
        try:
            dynamic_map = json.loads(dynamic_raw)
            if isinstance(dynamic_map, dict):
                for img_url in dynamic_map.keys():
                    _add(img_url)
        except Exception:
            pass

    _add(sel.css("#landingImage::attr(src)").get())
    return urls


def _extract_variant_dimensions(sel: Selector) -> Dict[str, str]:
    dims: Dict[str, str] = {}
    for block in sel.css('#twister div[id^="variation_"], #twister_feature_div div[id^="variation_"]'):
        label = _clean_text(" ".join(block.css(".a-form-label::text").getall())).rstrip(":").strip()
        if not label:
            block_id = block.attrib.get("id", "")
            label = block_id.replace("variation_", "").replace("_name", "").replace("_", " ").strip().title()
        value = _clean_text(" ".join(block.css(".selection::text").getall()))
        if label and value:
            dims[label] = value
    return dims


def extract_sibling_variant_asins(html: str, current_asin: str) -> List[str]:
    if not html:
        return []
    sel = Selector(text=html)
    current = (current_asin or "").upper()
    asins: List[str] = []
    seen = set()

    for li in sel.css("ul[data-a-button-group] li[data-asin]"):
        asin = (li.attrib.get("data-asin") or "").strip().upper()
        if not asin or asin == current or asin in seen:
            continue

        classes = li.attrib.get("class", "")
        initially_unavail = (li.attrib.get("data-initiallyunavailable") or "").lower() == "true"
        disabled_classes = (
            "a-button-unavailable" in classes
            or "default-slot-unavailable" in classes
            or "a-button-disabled" in classes
            or bool(li.css(".a-button-unavailable, .a-button-disabled"))
        )
        if initially_unavail or disabled_classes:
            continue

        seen.add(asin)
        asins.append(asin)

    return asins


def parse_pdp_page(
    html: str,
    asin: str,
    country: Dict[str, Any],
    category: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    sel = Selector(text=html or "")
    domain = country.get("domain", "www.amazon.ae")
    c_code = country.get("code", "ae")
    currency = country.get("currency", "AED")
    store_id = country.get("store_id")

    title = _clean_text(sel.css("#productTitle::text").get())
    specs = _extract_specs(sel)
    brand = _extract_brand(sel, specs)
    availability, is_buyable = _extract_availability(sel)

    selling_price = _first_price(sel, SELLING_PRICE_SELECTORS)
    basis_price = _first_price(sel, BASIS_PRICE_SELECTORS)

    if not is_buyable and selling_price is None:
        price = None
        sale_price = None
    elif selling_price is not None:
        if basis_price is not None and basis_price > selling_price:
            price = basis_price
            sale_price = selling_price
        else:
            price = selling_price
            sale_price = selling_price
    else:
        price = None
        sale_price = None

    seller_name = _extract_seller_name(sel)
    images = _extract_images(sel)
    variant_dimensions = _extract_variant_dimensions(sel)

    model_number = None
    mpn = None
    ean = None
    for k, v in specs.items():
        kl = k.lower()
        if not model_number and kl in ("item model number", "model number", "model name"):
            model_number = v
        if not mpn and kl in ("manufacturer reference", "part number", "mpn"):
            mpn = v
        if not ean and kl in ("ean", "gtin", "upc", "barcode"):
            ean = v
    if not mpn and model_number:
        mpn = model_number

    cat_id = (category or {}).get("id", "")
    cat_name = (category or {}).get("name", "")
    if not cat_name:
        crumbs = [_clean_text(c) for c in sel.css("#wayfinding-breadcrumbs_feature_div ul li a::text").getall()]
        crumbs = [c for c in crumbs if c]
        if crumbs:
            cat_name = " > ".join(crumbs)

    return {
        "sku": asin.upper(),
        "url": f"https://{domain}/dp/{asin.upper()}",
        "title": title,
        "brand": brand,
        "price": price,
        "sale_price": sale_price,
        "currency": currency,
        "is_buyable": is_buyable,
        "availability": availability,
        "seller_name": seller_name,
        "category_id": cat_id,
        "category_name": cat_name,
        "country_code": c_code,
        "store_id": store_id,
        "mpn": mpn,
        "model_number": model_number,
        "ean": ean,
        "images": images,
        "specs": specs,
        "variant_dimensions": variant_dimensions,
    }
