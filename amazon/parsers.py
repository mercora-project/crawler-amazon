from datetime import datetime, timezone
import html as html_lib
import json
import re
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlparse
from scrapy import Selector

from amazon.services.tools import (
    calculate_discount_percent,
    canonicalize_url,
    clean_title,
    extract_model_and_mpn,
    extract_storage_and_ram,
    normalize_brand,
    normalize_specs,
    parse_price as _tools_parse_price,
    validate_gtin,
)
from amazon.settings import IGNORED_BRANDS

ASIN_RE = re.compile(r"/(?:dp|gp/product)/([A-Za-z0-9]{10})", re.IGNORECASE)
VALID_ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")
BIDI_RE = re.compile(r"[\u200e\u200f\u202a-\u202e]")
PRICE_RE = re.compile(r"(\d[\d,]*\.?\d*)")
ASSET_ID_RE = re.compile(r"/images/I/([A-Za-z0-9+_-]+)\.")
COLOR_IMAGES_RE = re.compile(r"['\"]colorImages['\"]\s*:\s*\{\s*['\"]initial['\"]\s*:\s*", re.DOTALL)

SKIP_SPEC_KEYS = {"customer reviews", "best sellers rank"}
ALLOWED_VARIANT_ROWS = ("color_name", "size_name", "scent_name", "configuration", "flavor_name")

SELLING_PRICE_SELECTORS = (
    ".apex-pricetopay-accessibility-label::text",
    "span.apex-pricetopay-value span[aria-hidden='true']::text",
    "#corePriceDisplay_desktop_feature_div span.a-price:not(.a-text-price):not([data-a-strike='true']) .a-offscreen::text",
    "#corePrice_feature_div span.a-price:not(.a-text-price):not([data-a-strike='true']) .a-offscreen::text",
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


def _node_text(node: Selector) -> str:
    return _clean_text(" ".join(node.xpath(".//text()[not(ancestor::script) and not(ancestor::style)]").getall()))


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
    val = _tools_parse_price(match.group(1))
    return val if (val is not None and val > 0) else None


def _first_price(sel: Selector, selectors: tuple[str, ...]) -> Optional[float]:
    for css in selectors:
        for raw in sel.css(css).getall():
            val = parse_price(raw)
            if val is not None:
                return val
    return None


def _extract_selling_price(sel: Selector) -> Optional[float]:
    for container in sel.css("#corePriceDisplay_desktop_feature_div, #corePrice_feature_div"):
        for price_node in container.css(".priceToPay:not([data-a-strike='true']):not(.a-text-price)"):
            offscreen = parse_price(price_node.css(".a-offscreen::text").get())
            if offscreen is not None:
                return offscreen

            raw_whole = _clean_text(" ".join(price_node.css(".a-price-whole::text").getall()))
            whole_digits = re.sub(r"[^\d]", "", raw_whole)
            if whole_digits:
                raw_frac = _clean_text(" ".join(price_node.css(".a-price-fraction::text").getall()))
                frac_digits = re.sub(r"[^\d]", "", raw_frac)
                combined = f"{whole_digits}.{frac_digits}" if frac_digits else whole_digits
                reconstructed = parse_price(combined)
                if reconstructed is not None:
                    return reconstructed

    return _first_price(sel, SELLING_PRICE_SELECTORS)


def _extract_specs(sel: Selector) -> Dict[str, str]:
    raw_specs: Dict[str, str] = {}

    def _add_spec(key: str, val: str) -> None:
        k = key.rstrip(":").strip()
        v = val.strip()
        if not k or not v:
            return
        if k.lower() in SKIP_SPEC_KEYS:
            return
        raw_specs.setdefault(k, v)

    for row in sel.css(
        "#productOverview_feature_div table tr, "
        "table.prodDetTable tr, "
        "#prodDetails table tr, "
        "#productDetails_techSpec_section_1 tr, "
        "#productDetails_techSpec_section_2 tr, "
        "#productDetails_detailBullets_sections1 tr, "
        "#productDetails_db_sections tr, "
        "#technicalSpecifications_section_1 tr"
    ):
        ths = row.css("th")
        tds = row.css("td")
        if ths and tds:
            _add_spec(_node_text(ths[0]), _node_text(tds[0]))
        elif len(tds) >= 2:
            _add_spec(_node_text(tds[0]), _node_text(tds[1]))

    for li in sel.css("#detailBullets_feature_div li, #detailBulletsWrapper_feature_div li"):
        bold_nodes = li.css("span.a-text-bold")
        if bold_nodes:
            key = _node_text(bold_nodes[0]).rstrip(":").strip()
            val_nodes = li.css("span.a-list-item > span:not(.a-text-bold)")
            val = _clean_text(" ".join(_node_text(n) for n in val_nodes)) if val_nodes else ""
            if not val:
                full = _node_text(li)
                if ":" in full:
                    val = full.split(":", 1)[1].strip()
            _add_spec(key, val)

    return normalize_specs(raw_specs)


def _extract_brand(sel: Selector, specs: Dict[str, str]) -> Optional[str]:
    raw_brand = _clean_text(sel.css("#bylineInfo::text").get())
    if not raw_brand:
        raw_brand = _clean_text(sel.css("#bylineInfo a::text").get())

    if raw_brand:
        cleaned = re.sub(r"^(?:Visit\s+the\s+|Brand:\s*)", "", raw_brand, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+Store$", "", cleaned, flags=re.IGNORECASE).strip()
        if cleaned and cleaned.lower() not in IGNORED_BRANDS:
            return normalize_brand(cleaned)

    for key in ("Brand", "Brand Name", "Manufacturer"):
        val = specs.get(key)
        if val and val.lower() not in IGNORED_BRANDS:
            return normalize_brand(val)

    return None


def _extract_availability(sel: Selector) -> tuple[Optional[str], bool]:
    avail_parts = sel.xpath('//*[@id="availability"]//text()[not(ancestor::script) and not(ancestor::style)]').getall()
    avail_text = _clean_text(" ".join(avail_parts))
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


def _clean_seller(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    cleaned = _clean_text(raw)
    cleaned = re.sub(r"^(?:Shipper\s*/\s*Seller|Ships from and sold by|Sold by)\s*:?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+and\s+Fulfilled\s+by\s+.*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.rstrip(".").strip()
    return cleaned or None


def _extract_seller_name(sel: Selector) -> Optional[str]:
    leaf_selectors = (
        "#sellerProfileTriggerId::text",
        "#merchantInfoFeature_feature_div .offer-display-feature-text-message::text",
        'div[offer-display-feature-name="desktop-merchant-info"] .offer-display-feature-text-message::text',
        '#tabular-buybox .tabular-buybox-text[tabular-attribute-name="Sold by"] .a-size-small::text',
        '#tabular-buybox div[tabular-attribute-name="Sold by"] .tabular-buybox-text span::text',
    )
    for css in leaf_selectors:
        seller = _clean_seller(sel.css(css).get())
        if seller:
            return seller

    merchant_parts = sel.xpath('//*[@id="merchant-info"]//text()[not(ancestor::script) and not(ancestor::style)]').getall()
    return _clean_seller(" ".join(merchant_parts))


def _extract_color_images_initial(html: str) -> List[Dict[str, Any]]:
    if not html:
        return []
    match = COLOR_IMAGES_RE.search(html)
    if not match:
        return []
    try:
        parsed, _ = json.JSONDecoder().raw_decode(html, match.end())
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def _image_asset_key(url: str) -> str:
    m = ASSET_ID_RE.search(url)
    return m.group(1) if m else url


def _extract_images(sel: Selector, html: str = "") -> List[str]:
    urls: List[str] = []
    seen_assets = set()

    def _add(u: Optional[str]) -> None:
        if not u or not u.startswith("http"):
            return
        key = _image_asset_key(u)
        if key not in seen_assets:
            seen_assets.add(key)
            urls.append(u)

    hero_hires = sel.css("#landingImage::attr(data-old-hires)").get()
    if hero_hires:
        _add(hero_hires)
    else:
        dynamic_raw = sel.css("#landingImage::attr(data-a-dynamic-image)").get()
        if dynamic_raw:
            try:
                dynamic_map = json.loads(dynamic_raw)
                if isinstance(dynamic_map, dict) and dynamic_map:
                    largest_url = max(
                        dynamic_map.items(),
                        key=lambda kv: (kv[1][0] * kv[1][1]) if isinstance(kv[1], (list, tuple)) and len(kv[1]) >= 2 else 0,
                    )[0]
                    _add(largest_url)
            except Exception:
                pass

    for item in _extract_color_images_initial(html):
        if isinstance(item, dict):
            _add(item.get("hiRes") or item.get("large"))

    if len(urls) <= 1:
        for thumb in sel.css("#altImages li.imageThumbnail img::attr(src)").getall():
            lower_thumb = thumb.lower()
            if (
                "play-icon" in lower_thumb
                or "360_icon" in lower_thumb
                or "transparent-pixel" in lower_thumb
                or lower_thumb.endswith(".gif")
            ):
                continue
            asset_match = ASSET_ID_RE.search(thumb)
            if asset_match and asset_match.group(1).startswith("11"):
                continue
            upgraded = re.sub(r"\._[^/]+_\.(?=[a-z]+(?:[?#]|$))", "._AC_SL1500_.", thumb, flags=re.IGNORECASE)
            _add(upgraded)

    if not urls:
        _add(sel.css("#landingImage::attr(src)").get())

    return urls


DIM_KEY_ALIASES = {
    "colour": "color",
    "storage_capacity": "storage",
    "internal_memory": "storage",
    "memory_storage_capacity": "storage",
    "ram_size": "ram",
    "ram_memory_installed": "ram",
    "ram_memory_installed_size": "ram",
    "installed_ram_memory_size": "ram",
}


def _normalize_dim_key(raw: str) -> str:
    cleaned = _clean_text(raw).rstrip(":").strip().lower()
    cleaned = re.sub(r"[\s\-]+", "_", cleaned)
    if cleaned.endswith("_name"):
        cleaned = cleaned[:-5]
    cleaned = cleaned.strip("_")
    return DIM_KEY_ALIASES.get(cleaned, cleaned)


def _extract_regional_spec(title: str, specs_dict: Dict[str, str]) -> Optional[str]:
    candidates: List[str] = []
    for key in ("Version", "Model Version", "Warranty", "Region", "Edition"):
        val = specs_dict.get(key)
        if val:
            candidates.append(str(val))
    if title:
        candidates.append(title)

    lower = " | ".join(candidates).lower()
    if "tdra" in lower or "uae version" in lower or "uae spec" in lower:
        return "UAE_TDRA"
    if "middle east" in lower or "mea version" in lower or "gcc version" in lower:
        return "MIDDLE_EAST"
    if "international version" in lower or "global version" in lower:
        return "INTERNATIONAL"
    if "ksa version" in lower or "saudi version" in lower:
        return "KSA"
    return None


def _extract_variant_dimensions(sel: Selector, title: str, specs_dict: Dict[str, str]) -> Dict[str, str]:
    dims: Dict[str, str] = {}

    for block in sel.css('#twister div[id^="variation_"], #twister_feature_div div[id^="variation_"]'):
        raw_label = _clean_text(" ".join(block.css(".a-form-label::text").getall()))
        if not raw_label:
            raw_label = block.attrib.get("id", "").replace("variation_", "")
        key = _normalize_dim_key(raw_label)
        value = _clean_text(" ".join(block.css(".selection::text").getall()))
        if key and value:
            dims[key] = value

    for row in sel.css('#twister-plus-inline-twister div[id^="inline-twister-row-"], div[id^="inline-twister-row-"]'):
        raw_label = _clean_text(
            row.css('.dimension-heading::text, span[id^="inline-twister-dim-title-"]::text').get()
        )
        if not raw_label:
            raw_label = row.attrib.get("id", "").replace("inline-twister-row-", "")
        key = _normalize_dim_key(raw_label)
        value = _clean_text(
            row.css('.inline-twister-expanded-dimension-text::text, span[id^="inline-twister-expanded-dimension-text-"]::text').get()
        )
        if key and value and key not in dims:
            dims[key] = value

    storage, ram = extract_storage_and_ram(specs_dict, title)
    if storage and "storage" not in dims:
        dims["storage"] = storage
    if ram and "ram" not in dims:
        dims["ram"] = ram
    screen_size = specs_dict.get("Screen Size")
    if screen_size and "screen_size" not in dims:
        dims["screen_size"] = screen_size

    regional_spec = _extract_regional_spec(title, specs_dict)
    if regional_spec:
        dims["regional_spec"] = regional_spec

    return dims


def _extract_parent_asin(sel: Selector, html: str, fallback_asin: str) -> str:
    m = re.search(r'["\']parentAsin["\']\s*:\s*["\']([A-Z0-9]{10})["\']', html, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    inp = sel.css('input[name="parentAsin"]::attr(value)').get()
    if inp and VALID_ASIN_RE.match(inp.strip().upper()):
        return inp.strip().upper()
    return fallback_asin.upper()


def _extract_json_object_after(html: str, pattern: str) -> Dict[str, Any]:
    if not html:
        return {}
    match = re.search(pattern, html)
    if not match:
        return {}
    try:
        parsed, _ = json.JSONDecoder().raw_decode(html, match.end() - 1)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _is_style_node(node: Selector) -> bool:
    for attr_xpath in ("ancestor-or-self::*[@id]/@id", "ancestor-or-self::ul/@data-a-button-group"):
        for val in node.xpath(attr_xpath).getall():
            if "style_name" in val:
                return True
    return False


def extract_sibling_variant_asins(html: str, current_asin: str, include_styles: bool = False) -> List[str]:
    if not html:
        return []
    sel = Selector(text=html)
    current = (current_asin or "").strip().upper()
    asins: List[str] = []
    seen = set()

    def _add_candidate(raw: Optional[str]) -> None:
        cand = (raw or "").strip().upper()
        if not cand or cand == current or cand in seen:
            return
        if VALID_ASIN_RE.match(cand):
            seen.add(cand)
            asins.append(cand)

    if include_styles:
        twister_containers = sel.css(
            "ul[data-a-button-group], #twister, #twister_feature_div, "
            '#twister-plus-inline-twister, div[id^="inline-twister-row-"]'
        )
    else:
        allowed_selectors = []
        for dim in ALLOWED_VARIANT_ROWS:
            allowed_selectors.append(f"#variation_{dim}")
            allowed_selectors.append(f"#inline-twister-row-{dim}")
            allowed_selectors.append(f'ul[data-a-button-group*="{dim}"]')
        twister_containers = sel.css(", ".join(allowed_selectors))

    swatch_nodes = twister_containers.css("li[data-asin], div[data-asin], [data-csa-c-item-id]")
    has_dom_swatches = len(swatch_nodes) > 0

    for node in swatch_nodes:
        if not include_styles and _is_style_node(node):
            continue
        classes = node.attrib.get("class", "")
        initially_unavail = (node.attrib.get("data-initiallyunavailable") or "").lower() == "true"
        disabled_classes = (
            "a-button-unavailable" in classes
            or "default-slot-unavailable" in classes
            or "a-button-disabled" in classes
            or bool(node.css(".a-button-unavailable, .a-button-disabled"))
        )
        if initially_unavail or disabled_classes:
            continue

        _add_candidate(node.attrib.get("data-asin"))
        _add_candidate(node.attrib.get("data-csa-c-item-id"))

    if not has_dom_swatches:
        dim_data = _extract_json_object_after(html, r'["\']dimensionValuesDisplayData["\']\s*:\s*\{')
        if dim_data:
            dims_list = _extract_json_object_after(html, r'["\']dimensions["\']\s*:\s*\{')
            style_idx: Optional[int] = None
            if not include_styles and isinstance(dims_list, dict):
                # Fallback check if dimensions array/list wasn't a dict; handled below
                pass
            m_dims = re.search(r'["\']dimensions["\']\s*:\s*(\[[^\]]*\])', html)
            if not include_styles and m_dims:
                try:
                    dim_names = json.loads(m_dims.group(1))
                    if isinstance(dim_names, list) and "style_name" in dim_names:
                        style_idx = dim_names.index("style_name")
                except Exception:
                    style_idx = None

            current_style = None
            if style_idx is not None and current in dim_data and isinstance(dim_data[current], list):
                if style_idx < len(dim_data[current]):
                    current_style = dim_data[current][style_idx]

            for key, vals in dim_data.items():
                if style_idx is not None and current_style is not None and isinstance(vals, list):
                    if style_idx >= len(vals) or vals[style_idx] != current_style:
                        continue
                _add_candidate(str(key))

    return asins


def _extract_rating(sel: Selector) -> tuple[Optional[float], Optional[int]]:
    rating: Optional[float] = None
    raw_rating = _clean_text(
        sel.css('#acrPopover::attr(title), span[data-hook="rating-out-of-text"]::text').get()
    )
    if raw_rating:
        m = re.search(r"(\d+(?:\.\d+)?)", raw_rating)
        if m:
            try:
                rating = float(m.group(1))
            except ValueError:
                pass

    rating_count: Optional[int] = None
    raw_count = _clean_text(sel.css("#acrCustomerReviewText::text").get())
    if raw_count:
        m = re.search(r"(\d[\d,]*)", raw_count)
        if m:
            try:
                rating_count = int(m.group(1).replace(",", ""))
            except ValueError:
                pass

    return rating, rating_count


def _extract_feature_bullets(sel: Selector) -> List[str]:
    bullets: List[str] = []
    for li in sel.css("#feature-bullets ul li:not(.aok-hidden) span.a-list-item"):
        text = _node_text(li)
        if not text or text.lower().startswith("make sure this fits"):
            continue
        bullets.append(text)
    return bullets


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

    title = clean_title(_clean_text(sel.css("#productTitle::text").get()))
    specs_dict = _extract_specs(sel)
    brand = _extract_brand(sel, specs_dict)
    availability, is_buyable = _extract_availability(sel)

    selling_price = _extract_selling_price(sel)
    basis_price = _first_price(sel, BASIS_PRICE_SELECTORS)

    if not is_buyable and selling_price is None:
        current_price = None
        original_price = None
    elif selling_price is not None:
        current_price = selling_price
        original_price = basis_price if (basis_price is not None and basis_price > selling_price) else selling_price
    else:
        current_price = None
        original_price = None

    discount_percent = (
        None if current_price is None else (calculate_discount_percent(current_price, original_price) or 0.0)
    )

    seller_name = _extract_seller_name(sel)
    express_delivery = bool(
        sel.css("#prime_feature_div, #priceBadging_feature_div .a-icon-prime, #mir-layout-DELIVERY_BLOCK .a-icon-prime")
    )
    rating, rating_count = _extract_rating(sel)
    images = _extract_images(sel, html or "")
    feature_bullets = _extract_feature_bullets(sel)
    variant_dimensions = _extract_variant_dimensions(sel, title, specs_dict)
    parent_asin = _extract_parent_asin(sel, html or "", asin)

    model_number = extract_model_and_mpn(title, specs_dict, brand=brand)
    mpn = None
    gtin = None
    for k, v in specs_dict.items():
        kl = k.lower()
        if not mpn and kl in ("manufacturer reference", "part number", "mpn"):
            mpn = v
        if not gtin and kl in ("ean", "gtin", "upc", "barcode"):
            cleaned_gtin = re.sub(r"[^\d]", "", str(v))
            if validate_gtin(cleaned_gtin):
                gtin = cleaned_gtin
    if not mpn and model_number:
        mpn = model_number

    crumbs = [_clean_text(c) for c in sel.css("#wayfinding-breadcrumbs_feature_div ul li a::text").getall()]
    breadcrumbs = [c for c in crumbs if c]
    category_path = " > ".join(breadcrumbs)
    cat_id = (category or {}).get("id", "")
    cat_name = (category or {}).get("name", "") or category_path

    raw_attributes_envelope = {
        "category_path": category_path,
        "breadcrumbs": breadcrumbs,
        "model_number": model_number,
        "mpn": mpn,
        "gtin": gtin,
        "ean_or_upc": gtin,
        "model_name": specs_dict.get("Model Name"),
        "condition": specs_dict.get("Item Condition") or "New",
        "discount_percent": discount_percent,
        "price_source": "pdp",
        "variant_dimensions": variant_dimensions,
        "images": images,
        "feature_bullets": feature_bullets,
        "family_id": parent_asin,
        "specs": specs_dict,
    }

    return {
        "sku": asin.upper(),
        "url": canonicalize_url(f"https://{domain}/dp/{asin.upper()}"),
        "title": title,
        "brand": brand,
        "model_number": model_number,
        "current_price": current_price,
        "original_price": original_price,
        "currency": currency,
        "country_code": c_code,
        "in_stock": is_buyable,
        "seller_name": seller_name,
        "express_delivery": express_delivery,
        "rating": rating,
        "rating_count": rating_count,
        "images": images,
        "specifications": specs_dict,
        "store_id": store_id,
        "category_id": cat_id,
        "category_name": cat_name,
        "raw_attributes_json": json.dumps(raw_attributes_envelope, ensure_ascii=False),
        "scraped_at_utc": datetime.now(timezone.utc).isoformat(),
        "availability": availability,
        "parent_asin": parent_asin,
    }


def _dim_key_to_label(raw_key: str) -> str:
    return _normalize_dim_key(raw_key)


def extract_twister_context(html: str, current_asin: str, include_styles: bool = False) -> Dict[str, Any]:
    sel = Selector(text=html or "")
    current = (current_asin or "").strip().upper()
    parent_asin = _extract_parent_asin(sel, html or "", current)

    m_type = re.search(r'["\']productType(?:Definition|Name)["\']\s*:\s*["\']([^"\']+)["\']', html or "")
    product_type_definition = m_type.group(1).strip() if m_type else "PRODUCT"

    m_group = re.search(r'["\']productGroupI[dD]["\']\s*:\s*["\']([^"\']+)["\']', html or "")
    product_group_id = m_group.group(1).strip() if m_group else "pc_display_on_website"

    available_asins: List[str] = []
    unavailable_asins: List[str] = []
    avail_seen = set()
    unavail_seen = set()
    variant_labels: Dict[str, Dict[str, str]] = {}

    if current and VALID_ASIN_RE.match(current):
        available_asins.append(current)
        avail_seen.add(current)

    if include_styles:
        twister_containers = sel.css(
            "ul[data-a-button-group], #twister, #twister_feature_div, "
            '#twister-plus-inline-twister, div[id^="inline-twister-row-"]'
        )
    else:
        allowed_selectors = []
        for dim in ALLOWED_VARIANT_ROWS:
            allowed_selectors.append(f"#variation_{dim}")
            allowed_selectors.append(f"#inline-twister-row-{dim}")
            allowed_selectors.append(f'ul[data-a-button-group*="{dim}"]')
        twister_containers = sel.css(", ".join(allowed_selectors))

    for row in twister_containers:
        raw_row_label = _clean_text(
            row.css('.a-form-label::text, .dimension-heading::text, span[id^="inline-twister-dim-title-"]::text').get()
        )
        if not raw_row_label:
            raw_row_label = row.attrib.get("id", "").replace("variation_", "").replace("inline-twister-row-", "")
        row_label = _normalize_dim_key(raw_row_label) if raw_row_label else ""

        for node in row.css("li[data-asin], div[data-asin], [data-csa-c-item-id]"):
            if not include_styles and _is_style_node(node):
                continue

            cand = (node.attrib.get("data-asin") or node.attrib.get("data-csa-c-item-id") or "").strip().upper()
            if not cand or not VALID_ASIN_RE.match(cand):
                continue

            swatch_val = _clean_text(
                node.css("img::attr(alt), span.swatch-title-text-display::text").get()
            )
            if row_label and swatch_val:
                variant_labels.setdefault(cand, {})[row_label] = swatch_val

            classes = node.attrib.get("class", "")
            initially_unavail = (node.attrib.get("data-initiallyunavailable") or "").lower() == "true"
            disabled_classes = (
                "a-button-unavailable" in classes
                or "default-slot-unavailable" in classes
                or "a-button-disabled" in classes
                or bool(node.css(".a-button-unavailable, .a-button-disabled"))
            )
            if initially_unavail or disabled_classes:
                if cand != current and cand not in avail_seen and cand not in unavail_seen:
                    unavail_seen.add(cand)
                    unavailable_asins.append(cand)
            else:
                if cand not in avail_seen:
                    avail_seen.add(cand)
                    available_asins.append(cand)

    dim_data = _extract_json_object_after(html or "", r'["\']dimensionValuesDisplayData["\']\s*:\s*\{')
    if dim_data:
        dim_names: List[str] = []
        m_disp = re.search(r'["\']dimensionsDisplay["\']\s*:\s*(\[[^\]]*\])', html or "")
        m_dims = re.search(r'["\']dimensions["\']\s*:\s*(\[[^\]]*\])', html or "")
        for m_arr in (m_disp, m_dims):
            if m_arr:
                try:
                    parsed_arr = json.loads(m_arr.group(1))
                    if isinstance(parsed_arr, list) and parsed_arr:
                        dim_names = [_dim_key_to_label(str(x)) for x in parsed_arr]
                        break
                except Exception:
                    pass

        for asin_key, vals in dim_data.items():
            cand = str(asin_key).strip().upper()
            if not VALID_ASIN_RE.match(cand) or not isinstance(vals, list):
                continue
            labels = variant_labels.setdefault(cand, {})
            for idx, val in enumerate(vals):
                if idx < len(dim_names) and val:
                    labels.setdefault(dim_names[idx], _clean_text(str(val)))

    if not include_styles:
        active_labels = variant_labels.get(current) or {}
        active_style = None
        for k, v in active_labels.items():
            if k.lower() in ("style", "style name", "style_name"):
                active_style = v
                break
        if active_style:
            def _same_style(cand_asin: str) -> bool:
                if cand_asin == current:
                    return True
                cand_labels = variant_labels.get(cand_asin) or {}
                for k, v in cand_labels.items():
                    if k.lower() in ("style", "style name", "style_name"):
                        return v == active_style
                return True

            available_asins = [a for a in available_asins if _same_style(a)]
            unavailable_asins = [a for a in unavailable_asins if _same_style(a)]

    all_variant_asins: List[str] = []
    all_seen = set()
    for a in available_asins + unavailable_asins:
        if a not in all_seen:
            all_seen.add(a)
            all_variant_asins.append(a)

    return {
        "parent_asin": parent_asin,
        "product_type_definition": product_type_definition,
        "product_group_id": product_group_id,
        "available_asins": available_asins,
        "unavailable_asins": unavailable_asins,
        "all_variant_asins": all_variant_asins,
        "variant_labels": variant_labels,
    }


def build_twister_ajax_url(
    parent_asin: str,
    landing_asin: str,
    variant_asins: List[str],
    product_type_definition: str = "PRODUCT",
    product_group_id: str = "pc_display_on_website",
    domain: str = "www.amazon.ae",
) -> str:
    params = {
        "isDimensionSlotsAjax": "1",
        "asinList": ",".join(variant_asins),
        "vs": "1",
        "asin": landing_asin,
        "parentAsin": parent_asin,
        "landingAsin": landing_asin,
        "productTypeDefinition": product_type_definition,
        "productGroupId": product_group_id,
        "isPrime": "0",
        "deviceOs": "unrecognized",
        "deviceType": "web",
        "showFancyPrice": "false",
        "twisterFlavor": "twisterPlusDesktopConfigurator",
    }
    return f"https://{domain}/gp/product/ajax/twisterDimensionSlotsDefault?{urlencode(params)}"


def parse_twister_ajax_response(raw_text: str) -> Dict[str, Dict[str, Any]]:
    if not raw_text:
        return {}

    results: Dict[str, Dict[str, Any]] = {}
    decoder = json.JSONDecoder()
    idx = 0
    length = len(raw_text)

    def _process_obj(obj: Any) -> None:
        if isinstance(obj, list):
            for elem in obj:
                _process_obj(elem)
            return
        if not isinstance(obj, dict):
            return

        asin = obj.get("ASIN") or obj.get("asin")
        if not asin:
            return
        asin_upper = str(asin).strip().upper()
        if not VALID_ASIN_RE.match(asin_upper):
            return

        content = (obj.get("Value") or {}).get("content") or {}
        twister_json = content.get("twisterSlotJson") or {}
        twister_div = content.get("twisterSlotDiv") or ""
        slot_sel = Selector(text=twister_div) if twister_div else None

        current_price = parse_price(twister_json.get("price"))
        if current_price is None and slot_sel is not None:
            for raw_p in slot_sel.css(".a-price .a-offscreen::text").getall():
                current_price = parse_price(raw_p)
                if current_price is not None:
                    break

        is_available = twister_json.get("isAvailable", True)
        in_stock_flag = twister_json.get("inStock", True)
        in_stock = bool(is_available and in_stock_flag) and (current_price is not None)

        original_price: Optional[float] = None
        if slot_sel is not None and current_price is not None:
            for css in (
                ".apex-basisprice-value .a-offscreen::text",
                ".apex-basisprice-value::text",
                ".a-text-price .a-offscreen::text",
            ):
                for raw_orig in slot_sel.css(css).getall():
                    cand_orig = parse_price(raw_orig)
                    if cand_orig is not None and cand_orig > current_price:
                        original_price = cand_orig
                        break
                if original_price is not None:
                    break

        if current_price is not None and (original_price is None or original_price <= current_price):
            original_price = current_price

        results[asin_upper] = {
            "current_price": current_price,
            "original_price": original_price,
            "in_stock": in_stock,
        }

    while idx < length:
        while idx < length and (raw_text[idx].isspace() or raw_text[idx : idx + 3] == "&&&" or raw_text[idx] == "&"):
            if raw_text[idx : idx + 3] == "&&&":
                idx += 3
            else:
                idx += 1
        if idx >= length:
            break
        try:
            obj, next_idx = decoder.raw_decode(raw_text, idx)
            _process_obj(obj)
            idx = next_idx
        except json.JSONDecodeError:
            next_sep = raw_text.find("&&&", idx)
            if next_sep == -1:
                break
            idx = next_sep + 3

    return results


def build_variants_payload(
    parsed_pdp: Dict[str, Any],
    twister_ctx: Dict[str, Any],
    twister_prices: Optional[Dict[str, Dict[str, Any]]] = None,
    domain: str = "www.amazon.ae",
) -> List[Dict[str, Any]]:
    active_sku = parsed_pdp["sku"]
    unavail_set = set(twister_ctx.get("unavailable_asins") or [])
    variant_labels = twister_ctx.get("variant_labels") or {}
    all_asins = twister_ctx.get("all_variant_asins") or [active_sku]

    pdp_dims: Dict[str, Any] = {}
    try:
        pdp_dims = json.loads(parsed_pdp.get("raw_attributes_json") or "{}").get("variant_dimensions") or {}
    except Exception:
        pass

    variants: List[Dict[str, Any]] = []
    for var_asin in all_asins:
        is_active = var_asin == active_sku
        if var_asin in unavail_set and not is_active:
            curr_price = None
            orig_price = None
            in_stock = False
        elif twister_prices and var_asin in twister_prices:
            tp = twister_prices[var_asin]
            curr_price = tp.get("current_price")
            orig_price = tp.get("original_price")
            in_stock = bool(tp.get("in_stock", False))
            if is_active and curr_price is None:
                curr_price = parsed_pdp.get("current_price")
                orig_price = parsed_pdp.get("original_price")
                in_stock = bool(parsed_pdp.get("in_stock", False))
        elif is_active:
            curr_price = parsed_pdp.get("current_price")
            orig_price = parsed_pdp.get("original_price")
            in_stock = bool(parsed_pdp.get("in_stock", False))
        else:
            curr_price = None
            orig_price = None
            in_stock = False

        dims = dict(variant_labels.get(var_asin) or {})
        if is_active and pdp_dims:
            for k, v in pdp_dims.items():
                dims.setdefault(k, v)

        discount_pct = (
            None if curr_price is None else (calculate_discount_percent(curr_price, orig_price) or 0.0)
        )

        variants.append({
            "sku": var_asin,
            "url": canonicalize_url(f"https://{domain}/dp/{var_asin}"),
            "current_price": curr_price,
            "original_price": orig_price,
            "discount_percent": discount_pct,
            "in_stock": in_stock,
            "dimensions": dims,
        })

    return variants


def attach_variants_to_parsed(parsed_pdp: Dict[str, Any], variants: List[Dict[str, Any]]) -> Dict[str, Any]:
    active_sku = parsed_pdp.get("sku")
    for var in variants:
        if var.get("sku") == active_sku:
            parsed_pdp["current_price"] = var.get("current_price")
            parsed_pdp["original_price"] = var.get("original_price")
            parsed_pdp["in_stock"] = bool(var.get("in_stock", False))
            break

    curr = parsed_pdp.get("current_price")
    orig = parsed_pdp.get("original_price")
    top_discount = None if curr is None else (calculate_discount_percent(curr, orig) or 0.0)

    parsed_pdp["variants"] = variants
    try:
        envelope = json.loads(parsed_pdp.get("raw_attributes_json") or "{}")
    except Exception:
        envelope = {}
    envelope["discount_percent"] = top_discount
    envelope["variants"] = variants
    parsed_pdp["raw_attributes_json"] = json.dumps(envelope, ensure_ascii=False)
    return parsed_pdp


def extract_browse_node_id(value: str) -> Optional[str]:
    if not value:
        return None
    text = value.strip()
    if text.isdigit():
        return text

    parsed = urlparse(text)
    qs = parse_qs(parsed.query)

    for rh_val in qs.get("rh", []):
        decoded_rh = unquote(rh_val)
        nodes = re.findall(r"\bn:(\d+)\b", decoded_rh)
        if nodes:
            return nodes[-1]

    for node_val in qs.get("node", []):
        cleaned = node_val.strip()
        if cleaned.isdigit():
            return cleaned

    decoded = unquote(text)
    rh_nodes = re.findall(r"\bn:(\d+)\b", decoded)
    if rh_nodes:
        return rh_nodes[-1]

    m_node = re.search(r"[?&]node=(\d+)", decoded)
    return m_node.group(1) if m_node else None


def build_browse_node_search_url(
    node_id: str,
    page: int = 1,
    domain: str = "www.amazon.ae",
    sort: Optional[str] = None,
) -> str:
    params = [("rh", f"n:{node_id}"), ("fs", "true")]
    if sort:
        params.append(("s", sort))
    if page > 1:
        params.append(("page", str(page)))
    return f"https://{domain}/s?{urlencode(params)}"


def _extract_card_selling_price(card: Selector) -> Optional[float]:
    for css in (
        "span.a-price:not(.a-text-price):not([data-a-strike='true']) .a-offscreen::text",
    ):
        for raw in card.css(css).getall():
            val = parse_price(raw)
            if val is not None:
                return val

    for price_node in card.css(".a-price:not(.a-text-price):not([data-a-strike='true'])"):
        raw_whole = _clean_text(" ".join(price_node.css(".a-price-whole::text").getall()))
        whole_digits = re.sub(r"[^\d]", "", raw_whole)
        if whole_digits:
            raw_frac = _clean_text(" ".join(price_node.css(".a-price-fraction::text").getall()))
            frac_digits = re.sub(r"[^\d]", "", raw_frac)
            combined = f"{whole_digits}.{frac_digits}" if frac_digits else whole_digits
            val = parse_price(combined)
            if val is not None:
                return val

    return None


def parse_search_results_page(
    html: str,
    country: Dict[str, Any],
    category: Dict[str, Any],
) -> List[Dict[str, Any]]:
    if not html:
        return []

    sel = Selector(text=html)
    domain = country.get("domain", "www.amazon.ae")
    c_code = country.get("code", "ae")
    c_prefix = country.get("prefix", "ae-en")
    currency = country.get("currency", "AED")
    store_id = country.get("store_id")
    cat_id = category.get("id", "")
    cat_name = category.get("name", "")

    results: List[Dict[str, Any]] = []
    seen_skus = set()
    utc_now = datetime.now(timezone.utc).isoformat()

    for card in sel.css('div[data-component-type="s-search-result"][data-asin]'):
        sku = (card.attrib.get("data-asin") or "").strip().upper()
        if not sku or not VALID_ASIN_RE.match(sku) or sku in seen_skus:
            continue

        classes = card.attrib.get("class", "").split()
        if "AdHolder" in classes or card.css('[data-component-type="sp-sponsored-result"]'):
            continue

        sponsored_labels = [
            _clean_text(t).lower()
            for t in card.css(
                ".puis-label-popover-default ::text, "
                ".s-label-popover-default ::text, "
                ".puis-sponsored-label-text ::text"
            ).getall()
        ]
        if "sponsored" in sponsored_labels or card.css(".puis-sponsored-label-text"):
            continue

        title_raw = ""
        for title_css in (
            '[data-cy="title-recipe"] a h2',
            "a h2",
            "h2 a",
        ):
            linked_nodes = card.css(title_css)
            if linked_nodes:
                title_raw = _node_text(linked_nodes[0])
                if title_raw:
                    break
        if not title_raw:
            title_raw = _clean_text(" ".join(card.css("h2 span::text").getall()))

        title = clean_title(title_raw)
        if not title:
            continue

        raw_brand = _clean_text(card.css('div[data-cy="title-recipe"] h2.a-size-mini span::text').get())
        brand = normalize_brand(raw_brand) if (raw_brand and raw_brand.lower() not in IGNORED_BRANDS) else None

        selling_price = _extract_card_selling_price(card)
        basis_price = _first_price(
            card,
            (
                "span.a-price.a-text-price .a-offscreen::text",
                "span.a-price[data-a-strike='true'] .a-offscreen::text",
            ),
        )

        card_text_lower = _node_text(card).lower()
        explicitly_unavailable = "currently unavailable" in card_text_lower or "out of stock" in card_text_lower

        if selling_price is not None and not explicitly_unavailable:
            sale_price = selling_price
            price = basis_price if (basis_price is not None and basis_price >= selling_price) else selling_price
            is_buyable = True
        else:
            sale_price = None
            price = None
            is_buyable = False

        seen_skus.add(sku)
        results.append({
            "sku": sku,
            "url": canonicalize_url(f"https://{domain}/dp/{sku}"),
            "title": title,
            "brand": brand,
            "price": price,
            "sale_price": sale_price,
            "is_buyable": is_buyable,
            "category_id": cat_id,
            "category_name": cat_name,
            "country_code": c_code,
            "country_prefix": c_prefix,
            "currency": currency,
            "store_id": store_id,
            "discovered_at_utc": utc_now,
        })

    return results


def parse_search_next_page(html: str, domain: str = "www.amazon.ae") -> Optional[str]:
    if not html:
        return None
    sel = Selector(text=html)
    href = sel.css("a.s-pagination-next:not(.s-pagination-disabled)::attr(href)").get()
    if not href:
        return None
    return urljoin(f"https://{domain}", href.strip())


def parse_child_browse_nodes(
    html: str,
    current_node_id: str,
    ancestor_node_ids: Optional[set] = None,
) -> List[Dict[str, str]]:
    if not html:
        return []

    sel = Selector(text=html)
    ancestors = ancestor_node_ids or set()
    children: List[Dict[str, str]] = []
    seen_nodes = set()

    def _try_add_link(link: Selector) -> None:
        if link.css(".s-back-arrow") or link.css("span.a-text-bold"):
            return
        aria_label = (link.attrib.get("aria-label") or "").strip().lower()
        if aria_label.startswith("go back"):
            return

        label = _node_text(link)
        if not label or "any department" in label.lower():
            return

        href = link.attrib.get("href") or ""
        nid = extract_browse_node_id(href)
        if not nid or nid == current_node_id or nid in ancestors or nid in seen_nodes:
            return

        seen_nodes.add(nid)
        children.append({"node_id": nid, "name": label})

    dept_items = sel.css("#departments li")
    has_active = bool(sel.css("#departments span.a-text-bold"))
    passed_active = False

    if dept_items:
        for li in dept_items:
            if li.css("span.a-text-bold") and not li.css(".s-back-arrow"):
                passed_active = True
                continue
            for link in li.css("a[href]"):
                if has_active and not passed_active:
                    li_cls = li.attrib.get("class", "")
                    link_cls = link.attrib.get("class", "")
                    if (
                        "s-navigation-indent-2" not in li_cls
                        and "s-navigation-indent-2" not in link_cls
                        and not li.css(".s-navigation-indent-2")
                    ):
                        continue
                _try_add_link(link)
    else:
        for link in sel.css("#departments a[href]"):
            _try_add_link(link)

    if not children:
        for link in sel.css(".apb-browse-refinements-indent-2 a[href]"):
            _try_add_link(link)

    return children


