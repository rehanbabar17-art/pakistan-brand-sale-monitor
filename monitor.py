#!/usr/bin/env python3
import argparse
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = BASE_DIR / "brands.json"
DEFAULT_LINKS_CONFIG = BASE_DIR / "links.json"
DEFAULT_STATE = BASE_DIR / "state" / "sale_state.json"
DEFAULT_LINK_HISTORY = BASE_DIR / "state" / "link_history.json"
SALE_WORDS = ("sale", "discount", "% off", "up to", "reduced price")
SENT_ALERTS_PATH = BASE_DIR / "state" / "sent_alerts.json"


def load_sent_alerts():
    if SENT_ALERTS_PATH.exists():
        with SENT_ALERTS_PATH.open(encoding="utf-8") as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    return {}


def save_sent_alerts(alerts_dict):
    SENT_ALERTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SENT_ALERTS_PATH.write_text(json.dumps(alerts_dict, indent=2) + "\n", encoding="utf-8")


def is_duplicate(alert_text, sent_alerts, ttl_days=None):
    alert_hash = hashlib.sha256(alert_text.encode("utf-8")).hexdigest()[:16]
    if alert_hash in sent_alerts:
        if ttl_days is None:
            return True
        try:
            prev_ts = datetime.fromisoformat(sent_alerts[alert_hash].replace("Z", "+00:00"))
            age_days = (datetime.now(timezone.utc) - prev_ts).total_seconds() / 86400
            if age_days < ttl_days:
                return True
        except Exception:
            return True
    sent_alerts[alert_hash] = datetime.now(timezone.utc).isoformat()
    # Keep up to 2500 entries so active brand hashes are never evicted
    if len(sent_alerts) > 2500:
        oldest = sorted(sent_alerts.items(), key=lambda x: x[1])[:500]
        for k, _ in oldest:
            del sent_alerts[k]
    return False


SALE_LAUNCH_RE = re.compile(
    r"\b(sale\s+is\s+(?:now\s+)?live|now\s+live|live\s+in[\s-]*stores|live\s+online|"
    r"sale\s+is\s+here|year[\s-]*end\s+sale|mid[\s-]*winter\s+sale|winter\s+clearance\s+sale|"
    r"end\s+of\s+season\s+sale|mega\s+sale|flash\s+sale|new\s+year\s+sale|"
    r"blessed\s+friday|black\s+friday|11\.11|12\.12|azadi\s+sale|eid\s+sale)\b",
    re.I,
)
DISCOUNT_RE = re.compile(
    r"\b(?:(?:up\s*to|flat)\s*)?\d{1,3}(?:\.\d+)?\s*%\s*(?:off|discount)\b"
    r"|\b(?:save|flat)\s+(?:up\s*to\s*)?\d{1,3}(?:\.\d+)?\s*%",
    re.I,
)


def load_json(path):
    with Path(path).expanduser().open(encoding="utf-8") as file_handle:
        return json.load(file_handle)


def save_state(state, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def normalize_url(url):
    parts = urlsplit(url)
    return f"{parts.netloc.lower()}{parts.path.rstrip('/').lower()}"


def clean_discounts(discounts):
    cleaned = [re.sub(r"\s+", " ", item).strip().capitalize() for item in discounts]
    return list(dict.fromkeys(cleaned))


MAX_DISCOUNT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")


TIJARA_BRAND_ALIASES = {
    "khaadi": "khaadi",
    "sapphire": "sapphire",
    "gul ahmed": "gul ahmed",
    "sana safinaz": "sana safinaz",
    "limelight": "limelight",
    "alkaram studio": "alkaram",
    "nishat linen": "nishat linen",
    "outfitters": "outfitters",
    "bonanza satrangi": "bonanza satrangi",
    "beechtree": "beechtree",
    "bata pakistan": "bata",
    "ndure": "ndure",
    "servis shoes": "servis",
    "breakout": "breakout",
    "chenone": "chenone",
    "monark clothing": None,
    "j. junaid jamshed": "junaid jamshed",
    "maria.b.": "maria.b.",
    "asim jofa": None,
    "edenrobe": "edenrobe",
    "cougar": "cougar",
    "stylo": "stylo",
    "shoeplanet": "shoe planet",
    "one degree shoes": None,
    "one western wear": None,
    "lama": None,
    "salt by ideas": None,
    "bacha party": None,
    "mini minors": "minnie minors",
    "hush puppies": "hush puppies",
    "saeed ghani": "saeed ghani",
    "urban sole": None,
    "starlet shoes": "starlet",
    "unze london": "unze",
    "logo pakistan": "logo",
    "ethnic by outfitters": "ethnic",
    "furor jeans": "furor",
}


def extract_tijara_tracked_brands(page_text, tracked_names):
    """Return a list of tracked brands whose Tijara slug appears on the page."""
    found = []
    lower_text = page_text.lower()
    for name in tracked_names:
        slug = TIJARA_BRAND_ALIASES.get(name.lower())
        if slug and re.search(r"\b" + re.escape(slug) + r"\b", lower_text):
            found.append(name)
    return found


TIJARA_MIN_DEAL_PCT = 50
TIJARA_NOISE = ("bags", "unstitched", "suits", "pret", "wear", "khussas", "handbags", "shop", "featured", "collection", "catalog", "department", "women", "men")


def scan_tijara_top_deals(tracked_names, min_pct=TIJARA_MIN_DEAL_PCT):
    """Fetch Brand Tijara brands-on-sale page and return ALL brands with >= min_pct off."""
    page_html, _ = fetch_page("https://www.brandtijara.com/brands-on-sale")
    title, headings, products, discounts, lower_text, links = extract_page(page_html, "https://www.brandtijara.com/brands-on-sale")
    brand_pct = {}
    brand_slug = {}
    for match in re.finditer(r"([a-zA-Z 0-9\.]+?)\s+sale[^\d]*?up\s*to\s*(\d+)%\s*off", lower_text, re.I):
        brand = match.group(1).strip().lower()
        pct = int(match.group(2))
        if pct > brand_pct.get(brand, 0):
            brand_pct[brand] = pct
            brand_slug[brand] = brand

    results = []
    for brand, pct in brand_pct.items():
        if pct >= min_pct:
            words = brand.split()
            if len(words) > 4 or any(w in TIJARA_NOISE for w in words):
                continue
            display_name = brand.strip().title()
            results.append((display_name, pct, brand))
    results.sort(key=lambda item: -item[1])
    return results

SALESIREN_MIN_DEAL_PCT = 50


def scan_salesiren_top_deals(min_pct=SALESIREN_MIN_DEAL_PCT):
    """Fetch salesiren.pk and return ALL brands with >= min_pct off."""
    page_html, _ = fetch_page("https://salesiren.pk/")
    cards = re.findall(r'data-discount="(\d+)"[^>]*data-name="([^"]*)"[^>]*data-upcoming="(\d+)"', page_html)
    results = []
    seen = set()
    for disc, name, upcoming in cards:
        pct = int(disc)
        if pct < min_pct:
            continue
        key = name.strip().lower()
        if key in seen:
            continue
        seen.add(key)
        results.append((name.strip(), pct, key, upcoming == '1'))
    results.sort(key=lambda item: -item[1])
    return results


def _matches_salesiren_card(tracked_name, card_name):
    t_low = tracked_name.lower()
    c_low = card_name.lower()
    if t_low in c_low or c_low in t_low:
        return True
    alias = TIJARA_BRAND_ALIASES.get(t_low)
    if alias and re.search(r"\b" + re.escape(alias) + r"\b", c_low):
        return True
    return False


def scan_salesiren_upcoming(tracked_names):
    """Check which tracked brands have upcoming sales on salesiren.pk."""
    page_html, _ = fetch_page("https://salesiren.pk/")
    cards = re.findall(r'data-discount="(\d+)"[^>]*data-name="([^"]*)"[^>]*data-upcoming="(\d+)"', page_html)
    found = []
    for disc, name, upcoming in cards:
        if upcoming != '1':
            continue
        for tname in tracked_names:
            if _matches_salesiren_card(tname, name):
                found.append(tname)
                break
    return found


def extract_salesiren_tracked_brands(tracked_names):
    """Check which of the tracked brands appear on salesiren.pk."""
    page_html, _ = fetch_page("https://salesiren.pk/")
    all_cards = re.findall(r'data-name="([^"]*)"', page_html)
    found = []
    for name in tracked_names:
        for card in all_cards:
            if _matches_salesiren_card(name, card):
                found.append(name)
                break
    return found


def max_discount_percent(discounts):
    best = 0
    for entry in discounts:
        match = MAX_DISCOUNT_RE.search(entry)
        if match:
            value = float(match.group(1))
            if value > best:
                best = value
    return best


def extract_page(page_html, base_url):
    class PageParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.title_parts = []
            self.headings = []
            self.text_parts = []
            self.products = set()
            self.links = set()
            self.skip_depth = 0
            self.in_title = False
            self.heading_tag = None
            self.heading_text = []

        def handle_starttag(self, tag, attributes):
            attributes = dict(attributes)
            if tag in {"script", "style", "noscript", "svg"}:
                self.skip_depth += 1
                return
            if tag in {"h1", "h2", "h3"}:
                self.heading_tag = tag
                self.heading_text = []
            if tag == "a" and "/products/" in attributes.get("href", "").lower():
                self.products.add(normalize_url(attributes["href"]))
            href = attributes.get("href", "").strip()
            if href and not href.startswith(("mailto:", "tel:", "javascript:", "data:")):
                absolute_url = urljoin(base_url, href).split("#", 1)[0]
                if absolute_url.startswith(("http://", "https://")):
                    self.links.add(absolute_url)
            if tag == "title" and not self.title_parts:
                self.in_title = True

        def handle_endtag(self, tag):
            if tag in {"script", "style", "noscript", "svg"}:
                self.skip_depth = max(0, self.skip_depth - 1)
                return
            if tag == "title":
                self.in_title = False
            if tag == self.heading_tag:
                heading = " ".join("".join(self.heading_text).split())
                if heading:
                    self.headings.append(heading)
                self.heading_tag = None
                self.heading_text = []

        def handle_data(self, data):
            if self.skip_depth:
                return
            if self.in_title:
                self.title_parts.append(data)
            elif self.heading_tag:
                self.heading_text.append(data)
            self.text_parts.append(data)

    parser = PageParser()
    parser.feed(page_html)
    parser.close()
    title = " ".join("".join(parser.title_parts).split())
    visible_text = " ".join(parser.text_parts)
    discounts = sorted(set(DISCOUNT_RE.findall(visible_text)))
    return (
        title,
        parser.headings,
        sorted(parser.products),
        discounts,
        visible_text.lower(),
        sorted(parser.links),
    )


def make_fingerprint(title, headings, products, discounts):
    relevant_headings = [item for item in headings if any(word in item.lower() for word in SALE_WORDS)]
    noise_words = r"(?:icon-\w+|Quick\s*view|instagram|hamburger|account|search|chevron|bag-minimal|email|American\s*Express|Mastercard|Visa|cardicon-\w+)"
    cleaned_title = re.sub(noise_words, "", title, flags=re.I).strip()
    cleaned_title = re.sub(r"\s+", " ", cleaned_title)
    payload = json.dumps(
        {
            "title": cleaned_title,
            "headings": relevant_headings[:40],
            "discounts": discounts,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
def make_content_fingerprint(title, headings, links, discounts, lower_text):
    digest = hashlib.sha256()
    values = (
        title,
        "\n".join(headings),
        "\n".join(links),
        "\n".join(discounts),
        " ".join(lower_text.split()),
    )
    for value in values:
        digest.update(value.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def fetch_page(url):
    request = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; PakistanSaleMonitor/1.0)",
            "Accept-Language": "en-US,en;q=0.9,ur;q=0.8",
        },
    )
    with urlopen(request, timeout=30) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        page_html = response.read().decode(charset, errors="replace")
        final_url = response.geturl()
    return page_html, final_url
def fetch_json_url(url, timeout=12):
    request = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; PakistanSaleMonitor/1.0)",
            "Accept": "application/json",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        return json.loads(response.read().decode(charset, errors="replace"))


def _clean_variant_size(raw_title):
    """Normalize Shopify variant title (e.g. 'XS / Blue / JJLT-S-24-447 FB/ESSENTIAL') into a clean size label."""
    if not raw_title:
        return ""
    title = str(raw_title).strip()
    if title.lower() in ("default title", "default", "title"):
        return "Standard"
    parts = [p.strip() for p in title.split("/") if p.strip()]
    if len(parts) >= 2:
        # Keep first 1-2 meaningful segments (size / color) and drop long SKU codes
        cleaned_parts = []
        for part in parts[:2]:
            if len(part) <= 18 and not re.search(r"[A-Z]{2,}-\d{2,}", part):
                cleaned_parts.append(part)
        if cleaned_parts:
            return " / ".join(cleaned_parts)
        return parts[0][:20]
    return title[:24]


def check_shopify_sale(brand_url, max_items_saved=60):
    """Check Shopify JSON endpoints and return (sale_product_count, discount_labels, collection_title, sale_items)."""
    parts = urlsplit(brand_url)
    if not parts.scheme or not parts.netloc or "brandtijara" in parts.netloc.lower():
        return 0, [], "", []
    base_url = f"{parts.scheme}://{parts.netloc}"

    collection_title = ""
    collection_total = 0
    try:
        col_data = fetch_json_url(f"{base_url}/collections/sale.json", timeout=10)
        col = col_data.get("collection") or {}
        collection_title = (col.get("title") or "").strip()
        collection_total = int(col.get("products_count") or 0)
    except Exception:
        pass

    seen_handles = set()
    all_raw_products = []
    used_sale_collection = False

    for endpoint in (
        "/collections/sale/products.json?limit=250&page=1",
        "/collections/sale/products.json?limit=250&page=2",
        "/products.json?limit=250&page=1",
        "/products.json?limit=250&page=2",
    ):
        try:
            data = fetch_json_url(f"{base_url}{endpoint}", timeout=12)
            products = data.get("products")
            if not isinstance(products, list) or not products:
                continue
            if endpoint.startswith("/collections/sale/"):
                used_sale_collection = True
            for p in products:
                handle = p.get("handle") or str(p.get("id") or "")
                if handle and handle not in seen_handles:
                    seen_handles.add(handle)
                    all_raw_products.append(p)
            # If we already found a substantial sale collection, don't over-fetch general catalog pages
            if used_sale_collection and len(all_raw_products) >= 250 and endpoint.endswith("page=2"):
                break
        except Exception:
            continue

    if not all_raw_products:
        return 0, [], "", []

    sale_product_count = 0
    product_discounts = []
    sale_items = []

    for product in all_raw_products:
        max_prod_pct = 0.0
        best_in_stock_pct = 0.0
        best_sale_price = 0.0
        best_compare_at = 0.0
        in_stock_sale_price = 0.0
        in_stock_compare_at = 0.0
        avail_sizes = []
        all_sizes = []
        any_available = False

        for variant in product.get("variants") or []:
            try:
                price = float(variant.get("price") or 0)
                compare_at = float(variant.get("compare_at_price") or 0)
                is_avail = bool(variant.get("available", True))
                size_label = _clean_variant_size(variant.get("title"))

                if compare_at > price > 0:
                    pct = round((compare_at - price) / compare_at * 100, 1)
                    if 0 < pct <= 95:
                        if size_label and size_label not in all_sizes:
                            all_sizes.append(size_label)
                        if pct > max_prod_pct:
                            max_prod_pct = pct
                            best_sale_price = price
                            best_compare_at = compare_at
                        if is_avail:
                            any_available = True
                            if size_label and size_label not in avail_sizes:
                                avail_sizes.append(size_label)
                            if pct > best_in_stock_pct:
                                best_in_stock_pct = pct
                                in_stock_sale_price = price
                                in_stock_compare_at = compare_at
            except (ValueError, TypeError):
                continue

        if max_prod_pct > 0:
            sale_product_count += 1
            effective_pct = best_in_stock_pct if any_available and best_in_stock_pct > 0 else max_prod_pct
            effective_sale = in_stock_sale_price if any_available and in_stock_sale_price > 0 else best_sale_price
            effective_orig = in_stock_compare_at if any_available and in_stock_compare_at > 0 else best_compare_at
            product_discounts.append(round(max_prod_pct))

            handle = (product.get("handle") or "").strip()
            prod_url = f"{base_url}/products/{handle}" if handle else brand_url

            display_sizes = avail_sizes[:8] if any_available else all_sizes[:6]
            sale_items.append({
                "title": str(product.get("title") or "Sale Product").strip(),
                "discount_pct": round(effective_pct, 1),
                "sale_price": int(round(effective_sale)),
                "original_price": int(round(effective_orig)),
                "in_stock": any_available,
                "sizes": display_sizes,
                "url": prod_url,
            })

    if sale_product_count > 0:
        total_sale_products = sale_product_count
        if (
            used_sale_collection
            and collection_total > sale_product_count
            and sale_product_count >= 50
        ):
            total_sale_products = collection_total

        # Keep top in-stock items first, plus top sold-out items so users can inspect both
        in_stock_items = [i for i in sale_items if i["in_stock"]]
        sold_out_items = [i for i in sale_items if not i["in_stock"]]
        in_stock_items.sort(key=lambda item: (-item["discount_pct"], -(item["original_price"] - item["sale_price"])))
        sold_out_items.sort(key=lambda item: (-item["discount_pct"], -(item["original_price"] - item["sale_price"])))

        if sold_out_items:
            in_stock_quota = max(1, max_items_saved - min(12, len(sold_out_items)))
            combined_items = in_stock_items[:in_stock_quota] + sold_out_items[: max_items_saved - len(in_stock_items[:in_stock_quota])]
        else:
            combined_items = in_stock_items[:max_items_saved]

        max_pct = max(product_discounts)
        min_pct = min(product_discounts)
        if min_pct == max_pct:
            disc_label = f"Flat {max_pct}% off"
        else:
            disc_label = f"Up to {max_pct}% off"
        return total_sale_products, [disc_label], collection_title, combined_items

    return 0, [], "", []


CARD_PROMO_PROVIDERS = [
    ("PayPak", r"\bpaypak\b"),
    ("HBL", r"\b(?:hbl|habib\s*bank)\b"),
    ("Meezan Bank", r"\bmeezan(?:\s*bank)?\b"),
    ("Bank Alfalah", r"\b(?:bank\s*alfalah|alfa\s*(?:card|app|mall)|alfalah)\b"),
    ("UBL", r"\bubl\b"),
    ("MCB", r"\bmcb\b"),
    ("Standard Chartered", r"\b(?:standard\s*chartered|scb)\b"),
    ("Faysal Bank", r"\bfaysal\s*bank\b"),
    ("Allied Bank", r"\b(?:allied\s*bank|abl)\b"),
    ("Bank of Punjab", r"\b(?:bank\s*of\s*punjab|bop)\b"),
    ("Askari Bank", r"\baskari\s*bank\b"),
    ("JS Bank", r"\bjs\s*bank\b"),
    ("BankIslami", r"\bbankislami\b"),
    ("Soneri Bank", r"\bsoneri\s*bank\b"),
    ("Dubai Islamic Bank", r"\bdubai\s*islamic\b"),
    ("NayaPay", r"\bnayapay\b"),
    ("SadaPay", r"\bsadapay\b"),
    ("Easypaisa", r"\beasypaisa\b"),
    ("JazzCash", r"\bjazzcash\b"),
    ("UnionPay", r"\bunionpay\b"),
    ("Mastercard", r"\bmastercard\b"),
    ("Visa Card", r"\bvisa\s*(?:cards?|debit|credit)\b"),
]
CARD_OFFER_WORD_RE = re.compile(r"\b(?:off|discount|cashback|extra\s+off|instant\s+off|save|promo)\b", re.I)
CARD_PCT_RE = re.compile(r"\b(\d{1,2}(?:\.\d+)?)\s*%(?:\s*off)?", re.I)
CARD_CAP_RE = re.compile(
    r"(?:max(?:imum)?\s*(?:cap|discount|saving)?|up\s*to|cap)\s*[:\-]?\s*(?:pkr|rs\.?)\s*([0-9,]+)",
    re.I,
)


def extract_card_promos(page_html):
    """
    Detect bank/card-specific promotional offers (e.g. PayPak 50% off up to Rs. 2,000,
    HBL/Meezan/Alfalah card discounts) from a brand page while avoiding payment-footer logos.
    """
    if not page_html:
        return []
    body_html = re.sub(r"<head\b[^>]*>.*?</head>", " ", page_html, flags=re.I | re.S)
    clean = re.sub(r"<(script|style|noscript|svg)\b[^>]*>.*?</\1>", " ", body_html, flags=re.I | re.S)

    # Also capture descriptive alt / aria-label text from promo banner images on separate lines
    alt_lines = [
        html.unescape(m).strip()
        for m in re.findall(r'(?:alt|aria-label)=["\']([^"\']{8,220})["\']', clean, re.I)
    ]

    text_blocks = re.sub(
        r"</(?:div|section|p|li|tr|h[1-6]|a|article|aside|header|footer|span|button)[^>]*>",
        "\n",
        clean,
        flags=re.I,
    )
    text_blocks = re.sub(r"<[^>]+>", " ", text_blocks)
    text_blocks = html.unescape(text_blocks)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in [*text_blocks.splitlines(), *alt_lines]]
    lines = [ln for ln in lines if ln and len(ln) <= 220]

    promos = {}
    for i in range(len(lines)):
        for win_len in (1, 3):
            win = " ".join(lines[i:i + win_len]).strip()
            if len(win) > 280:
                continue
            offer_m = CARD_OFFER_WORD_RE.search(win)
            pct_m = CARD_PCT_RE.search(win)
            if not (offer_m and pct_m):
                continue
            pct_val = float(pct_m.group(1))
            if not (5 <= pct_val <= 90):
                continue
            around_pct = win[max(0, pct_m.start() - 25):min(len(win), pct_m.end() + 25)].lower()
            if any(bad in around_pct for bad in ("gst", "tax", "duty", "vat", "fee", "installment", "markup")):
                continue
            for pname, pat in CARD_PROMO_PROVIDERS:
                pm = re.search(pat, win, re.I)
                if not pm:
                    continue
                if abs(pm.start() - pct_m.start()) > 130 or abs(pm.start() - offer_m.start()) > 140:
                    continue
                cap_m = CARD_CAP_RE.search(win)
                max_cap = f"Rs. {cap_m.group(1)}" if cap_m else ""
                pct_clean = int(pct_val) if pct_val.is_integer() else round(pct_val, 1)
                details = f"{pct_clean}% OFF with {pname}"
                if max_cap:
                    details += f" (Max Cap: {max_cap})"
                excerpt = re.sub(r"\s+", " ", win).strip()[:180]
                score = (1 if max_cap else 0, pct_clean, -len(excerpt))
                existing = promos.get(pname)
                if not existing or score > existing["_score"]:
                    promos[pname] = {
                        "provider": pname,
                        "discount_pct": pct_clean,
                        "max_cap": max_cap,
                        "details": details,
                        "excerpt": excerpt,
                        "_score": score,
                    }

    out = []
    for p in promos.values():
        p.pop("_score", None)
        out.append(p)
    out.sort(key=lambda x: (-x["discount_pct"], x["provider"]))
    return out


def _extract_balanced_json_array(text, key='"timelinePosts":'):
    idx = text.find(key)
    if idx == -1:
        return None
    start = text.find("[", idx)
    if start == -1:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start : i + 1])
                    except Exception:
                        return None
    return None


def scrape_facebook_page_posts(fb_page_url, max_age_days=14):
    """
    Scrape recent public posts from a brand's Facebook Page without requiring login or Meta API keys
    by reading the server-rendered PagePluginV2 `timelinePosts` payload from Facebook's public
    page plugin endpoint (with optional FB_COOKIES support if configured).
    Returns a list of recent post dicts: [{"message": str, "created_time": int, "url": str}]
    """
    if not fb_page_url:
        return []
    fb_page_url = str(fb_page_url).strip()
    if not fb_page_url.startswith(("http://", "https://")):
        fb_page_url = f"https://www.facebook.com/{fb_page_url.lstrip('/')}"

    from urllib.parse import quote as url_quote

    plugin_url = (
        f"https://www.facebook.com/plugins/page.php?"
        f"href={url_quote(fb_page_url, safe='')}&tabs=timeline&width=500&height=800"
    )
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    fb_cookies = (os.getenv("FB_COOKIES") or "").strip()
    if fb_cookies:
        headers["Cookie"] = fb_cookies

    try:
        req = Request(plugin_url, headers=headers)
        with urlopen(req, timeout=15) as resp:
            raw_html = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return []

    raw_posts = _extract_balanced_json_array(raw_html, '"timelinePosts":')
    if not isinstance(raw_posts, list):
        return []

    now_ts = time.time()
    cutoff_ts = now_ts - (max_age_days * 86400)
    recent_posts = []
    for post in raw_posts:
        if not isinstance(post, dict):
            continue
        created_ts = int(post.get("createdTime") or 0)
        if created_ts and created_ts < cutoff_ts:
            continue
        msg = (post.get("message") or "").strip()
        if not msg:
            continue
        recent_posts.append({
            "message": msg,
            "created_time": created_ts,
            "reaction_count": int(post.get("reactionCount") or 0),
            "comment_count": int(post.get("commentCount") or 0),
            "share_count": int(post.get("shareCount") or 0),
            "url": fb_page_url,
        })
    return recent_posts


def check_brand(brand_url, fb_page_url=None):
    page_html, final_url = fetch_page(brand_url)

    title, headings, products, discounts, lower_text, links = extract_page(page_html, brand_url)
    shopify_count, shopify_discounts, shopify_col_title, shopify_items = check_shopify_sale(final_url)
    card_promos = extract_card_promos(page_html)

    # Check an explicit bank/card promo subpage if linked on the homepage and none found yet
    if not card_promos:
        for link in links:
            if re.search(r"(?:paypak|bank[-_]?discount|card[-_]?(?:offer|discount)|bank[-_]?offer)", link, re.I):
                try:
                    sub_html, _ = fetch_page(link)
                    card_promos = extract_card_promos(sub_html)
                    if card_promos:
                        break
                except Exception:
                    pass

    # Auto-discover Facebook page link from homepage if not explicitly configured
    if not fb_page_url:
        for link in links:
            if re.search(r"https?://(?:www\.|m\.|web\.)?facebook\.com/(?!sharer|share|tr\?|plugins|dialog|events|groups)[A-Za-z0-9._-]+", link, re.I):
                fb_page_url = link.rstrip("/")
                break

    # Scrape recent public Facebook page posts (last 14 days) for sale & bank/card announcements
    fb_recent_posts = scrape_facebook_page_posts(fb_page_url, max_age_days=14) if fb_page_url else []
    fb_sale_posts = []
    if fb_recent_posts:
        fb_combined_text = "\n\n".join(p["message"] for p in fb_recent_posts)
        fb_card_promos = extract_card_promos(fb_combined_text)
        if fb_card_promos:
            existing_providers = {cp["provider"].lower() for cp in card_promos}
            for fcp in fb_card_promos:
                if fcp["provider"].lower() not in existing_providers:
                    card_promos.append(fcp)
                    existing_providers.add(fcp["provider"].lower())

        for post in fb_recent_posts:
            msg = post["message"]
            post_discs = [m.group(0).strip() for m in DISCOUNT_RE.finditer(msg)]
            post_cards = extract_card_promos(msg)
            if post_discs or post_cards or any(w in msg.lower() for w in ("sale", "flat ", "% off", "blessed friday", "clearance")):
                fb_sale_posts.append({
                    "message": " ".join(msg.split())[:280],
                    "created_time": post["created_time"],
                    "discounts": clean_discounts(post_discs),
                    "url": fb_page_url,
                })
                if post_discs:
                    discounts = sorted(set(discounts + clean_discounts(post_discs)))

    if shopify_discounts:
        existing_max = max_discount_percent(discounts)
        shopify_max = max_discount_percent(shopify_discounts)
        if not discounts or shopify_max > existing_max:
            discounts = sorted(set(discounts + shopify_discounts))
    if shopify_col_title and shopify_col_title not in headings:
        headings = [shopify_col_title] + headings

    active = (
        shopify_count > 0
        or bool(card_promos)
        or bool(fb_sale_posts)
        or "sale" in brand_url.lower()
        or any(word in lower_text for word in SALE_WORDS)
    )
    sale_product_count = shopify_count if shopify_count > 0 else (len(products) if active else 0)
    fingerprint = make_fingerprint(title, headings, products, discounts)
    content_fingerprint = make_content_fingerprint(title, headings, links, discounts, lower_text)
    cleaned_discounts = clean_discounts(discounts) if discounts else []
    summary = title.strip() or "Active sale page"
    if cleaned_discounts:
        summary += f" — {', '.join(cleaned_discounts)}"
    if card_promos:
        card_str = ", ".join(cp["details"] for cp in card_promos[:2])
        summary += f" | Card Promo: {card_str}"
    if sale_product_count > 0:
        summary += f" ({sale_product_count} products on sale)"
    return {
        "active": active,
        "fingerprint": fingerprint,
        "content_fingerprint": content_fingerprint,
        "title": title,
        "summary": summary[:600],
        "product_count": sale_product_count if shopify_count > 0 else len(products),
        "sale_product_count": sale_product_count,
        "sale_items": shopify_items,
        "card_promos": card_promos,
        "facebook_page": fb_page_url or "",
        "facebook_posts": fb_sale_posts[:3],
        "link_count": len(links),
        "heading_count": len(headings),
        "text_length": len(lower_text),
        "discounts": cleaned_discounts,
    }, final_url
def extract_product_price(page_html):
    patterns = (
        re.compile(r'pdt_price(?:\\+)?"\s*:\s*(?:\\+)?"([^"\\]+)', re.I),
        re.compile(r'itemprop=["\']price["\'][^>]*content=["\']([^"\']+)', re.I),
        re.compile(r'"price"\s*:\s*"?([0-9][0-9,.]*)', re.I),
    )
    price_text = ""
    for pattern in patterns:
        match = pattern.search(page_html)
        if match:
            price_text = " ".join(match.group(1).split())
            break
    if not price_text:
        raise ValueError("Product price was not found")
    number_match = re.search(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?", price_text)
    if not number_match:
        raise ValueError(f"Invalid product price: {price_text}")
    digits = number_match.group().replace(",", "")
    try:
        price_value = float(digits)
    except ValueError as error:
        raise ValueError(f"Invalid product price: {price_text}") from error
    og_title = re.search(r'<meta\s+property="og:title"\s+content=["\']([^"\']+)', page_html, re.I)
    title_tag = re.search(r'<title>([^<]+)</title>', page_html, re.I)
    title = (og_title.group(1) if og_title else title_tag.group(1) if title_tag else "Product").strip()
    return title, price_text, price_value
def check_price(url):
    page_html, final_url = fetch_page(url)
    host = urlsplit(final_url).netloc.lower()
    if host == "s.daraz.pk":
        product_match = re.search(
            r"https://www\.daraz\.pk/products/[^\"'<> ]+",
            page_html,
            re.I,
        )
        if not product_match:
            raise ValueError("Could not resolve Daraz share link")
        final_url = product_match.group().split("?", 1)[0]
        page_html, final_url = fetch_page(final_url)
    title, price_text, price_value = extract_product_price(page_html)
    title = title.removesuffix(" | Daraz.pk")
    return {
        "active": False,
        "fingerprint": f"price:{price_value:.2f}",
        "title": title,
        "summary": f"Current price: {price_text}",
        "price": price_text,
        "price_value": price_value,
        "discounts": [],
    }, final_url
def describe_link_changes(previous, current, requested_url, final_url):
    if not previous:
        return ["Baseline saved"]
    changes = []
    if previous.get("title") != current.get("title"):
        changes.append(f"Title changed to: {current.get('title') or '(none)'}")
    if previous.get("heading_count") != current.get("heading_count"):
        changes.append(f"Headings {previous.get('heading_count', 0)} → {current.get('heading_count', 0)}")
    if previous.get("link_count") != current.get("link_count"):
        changes.append(f"Links {previous.get('link_count', 0)} → {current.get('link_count', 0)}")
    if previous.get("text_length") != current.get("text_length"):
        changes.append(f"Text length {previous.get('text_length', 0)} → {current.get('text_length', 0)}")
    if previous.get("discounts") != current.get("discounts"):
        discounts = ", ".join(current.get("discounts") or []) or "(none)"
        changes.append(f"Discounts now: {discounts}")
    if previous.get("url") != final_url:
        changes.append(f"Final URL changed to: {final_url}")
    if requested_url != final_url and previous.get("url") == final_url:
        changes.append(f"Redirects to: {final_url}")
    return changes or ["Page content changed"]
def save_history(history_path, events):
    history_path = Path(history_path)
    existing = load_json(history_path) if history_path.exists() else []
    if not isinstance(existing, list):
        existing = []
    save_state(existing + events, history_path)
def send_ntfy_alerts(alerts):
    topic = (os.getenv("NTFY_TOPIC") or "").strip()
    if not topic:
        return "ntfy skipped: NTFY_TOPIC is missing."
    raw_server = (os.getenv("NTFY_SERVER") or "https://ntfy.sh").strip().rstrip("/")
    if not raw_server:
        raw_server = "https://ntfy.sh"
    if not raw_server.startswith(("http://", "https://")):
        raw_server = f"https://{raw_server}"
    server = raw_server
    token = (os.getenv("NTFY_TOKEN") or "").strip()
    delivered = 0
    for alert in alerts:
        lines = [line.strip() for line in alert.splitlines() if line.strip()]
        title = lines[0] if lines else "Sale & Ad Monitor Alert"
        body = "\n".join(lines[1:]) or alert
        lower_title = title.lower()
        tag = "bell"
        if "card promo:" in lower_title:
            tag = "credit_card,tada"
        elif "sale launch:" in lower_title:
            tag = "fire,mega"
        elif "top deal" in lower_title or "50%" in lower_title or "60%" in lower_title or "70%" in lower_title:
            tag = "fire,loudspeaker" if ("ad" in lower_title or "campaign" in lower_title) else "fire"
        elif "ad" in lower_title or "campaign" in lower_title:
            tag = "loudspeaker,shopping_bags"
        elif "sale update" in lower_title:
            tag = "tada"
        elif "price" in lower_title:
            tag = "money_with_wings"
        elif "link changed" in lower_title:
            tag = "link"

        # Clean non-ASCII emojis from HTTP Title header to avoid '??' in ntfy notifications
        clean_title = re.sub(r"[^\x20-\x7e]+", " ", title)
        clean_title = re.sub(r"\s+", " ", clean_title).strip()[:200] or "Brand Sale & Ad Alert"

        # Extract click URL if present in alert body
        click_url = ""
        url_match = re.search(r"(https?://\S+)", alert)
        if url_match:
            click_url = url_match.group(1).rstrip(").,")

        headers = {
            "Title": clean_title,
            "Tags": tag,
            "Priority": "high",
        }
        if click_url:
            headers["Click"] = click_url

        request = Request(
            f"{server}/{topic}",
            data=body.encode("utf-8"),
            headers=headers,
        )
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        attempts = 0
        last_error = None
        while attempts < 4:
            attempts += 1
            try:
                with urlopen(request, timeout=30) as response:
                    delivered += int(200 <= response.status < 300)
                break
            except HTTPError as error:
                last_error = error
                if error.code == 429:
                    time.sleep(2 * attempts)
                    continue
                raise RuntimeError(f"ntfy returned HTTP {error.code}") from error
            except Exception as error:
                last_error = error
                time.sleep(2 * attempts)
        else:
            raise RuntimeError(f"ntfy still failing after retries: {last_error}") from last_error
        time.sleep(0.4)
    return f"ntfy delivery: {delivered}/{len(alerts)}."



def send_discord_alerts(alerts):
    webhook_url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return "Discord skipped: DISCORD_WEBHOOK_URL is missing."
    if not webhook_url.startswith(("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")):
        raise ValueError("DISCORD_WEBHOOK_URL is not a valid Discord webhook URL")

    delivered = 0
    for alert in alerts:
        lines = alert.splitlines()
        title = lines[0].replace("🛍️", "").replace("🔗", "").replace("💰", "").strip()
        description = "\n".join(lines[1:]) or alert
        payload = {
            "username": os.getenv("DISCORD_USERNAME", "Sale Monitor"),
            "embeds": [{
                "title": title[:256],
                "description": description[:4096],
                "color": 3447003,
            }],
        }
        avatar = os.getenv("DISCORD_AVATAR_URL", "").strip()
        if avatar:
            payload["avatar_url"] = avatar
        request = Request(
            webhook_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=30) as response:
                delivered += int(200 <= response.status < 300)
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"Discord returned HTTP {error.code}: {detail}") from error
    return f"Discord delivery: {delivered}/{len(alerts)}."


def telegram_settings(telegram_config):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    raw_chat_ids = os.getenv("TELEGRAM_CHAT_IDS")

    if not token or not raw_chat_ids:
        config = load_json(telegram_config) if Path(telegram_config).expanduser().exists() else {}
        token = token or config.get("botToken")
        raw_chat_ids = raw_chat_ids or json.dumps(config.get("chatIds") or [])

    try:
        parsed = json.loads(raw_chat_ids)
    except (json.JSONDecodeError, TypeError):
        parsed = raw_chat_ids
    if isinstance(parsed, list):
        chat_ids = [str(item).strip() for item in parsed if str(item).strip()]
    else:
        chat_ids = [item.strip() for item in str(parsed).split(",") if item.strip()]
    return token, chat_ids


def send_telegram(message, telegram_config):
    try:
        token, chat_ids = telegram_settings(telegram_config)
        if not token or not chat_ids:
            return "Telegram alert skipped: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_IDS is missing."

        delivered = 0
        errors = []
        for chat_id in chat_ids:
            request = Request(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data=json.dumps(
                    {"chat_id": chat_id, "text": message, "disable_web_page_preview": True}
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            try:
                with urlopen(request, timeout=20) as response:
                    delivered += int(200 <= response.status < 300)
            except HTTPError as error:
                errors.append(f"{chat_id}: HTTP {error.code}")
        result = f"Telegram delivery: {delivered}/{len(chat_ids)} chats."
        return result + (f" Errors: {'; '.join(errors)}" if errors else "")
    except Exception as error:
        return f"Telegram delivery failed: {error}"


def send_android_notifications(alerts):
    command = shutil.which("termux-notification")
    if not command:
        return "Android notifications skipped: termux-notification not found."
    delivered = 0
    errors = []
    for index, message in enumerate(alerts):
        lines = message.splitlines()
        title = lines[0].replace("🛍️", "").replace("🔗", "").replace("💰", "").strip() if lines else "Monitor update"
        if "has a sale update" in title:
            title = title.replace("has a sale update", "").strip() + " sale update"
        content = "\n".join(lines[1:]) or "A tracked sale was updated."
        try:
            result = subprocess.run(
                [
                    command,
                    "-t",
                    title,
                    "-c",
                    content,
                    "--id",
                    str(730000 + index),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
                check=False,
            )
            delivered += int(result.returncode == 0)
            if result.returncode != 0:
                errors.append(result.stderr.strip())
        except Exception as error:
            errors.append(str(error))
    result = f"Android notifications: {delivered}/{len(alerts)}."
    return result + (f" Errors: {'; '.join(errors)}" if errors else "")


def normalize_brand_key(name):
    """Canonical brand key so Brand Tijara, Sale Siren, and tracked brands share one deduplication identity."""
    clean = re.sub(r"\(.*?\)", "", str(name or "")).strip().lower()
    clean = re.sub(
        r"\b(women sale|men sale|pakistan|shoes|clothing|western wear|studio|official|linen|satrangi|by ideas|by outfitters|london|jeans)\b",
        "",
        clean,
        flags=re.I,
    )
    clean = re.sub(r"[^a-z0-9]+", " ", clean).strip()
    if clean == "ethnc":
        clean = "ethnic"
    return clean or str(name or "").strip().lower()


def discount_tier_bucket(pct):
    """Bucket discount percentages into 10% tiers (e.g. 73% and 74% both map to 70) to ignore minor 1-3% fluctuations."""
    try:
        val = float(pct or 0)
        if val <= 0:
            return 0
        return int(val // 10) * 10
    except (ValueError, TypeError):
        return 0


def is_sale_catalog_surge(previous, current):
    """
    Detect when a brand that already has stale clearance items (e.g. 40 leftover items at 71% off)
    launches a real storewide sale causing its sale catalog to surge dramatically (e.g. 40 -> 309).
    """
    if not previous or not isinstance(previous, dict) or not current or not current.get("active"):
        return False
    prev_count = int(previous.get("sale_product_count") or previous.get("product_count") or 0)
    curr_count = int(current.get("sale_product_count") or current.get("product_count") or 0)
    return curr_count >= 50 and prev_count > 0 and curr_count >= max(prev_count * 2, prev_count + 50)


def is_significant_brand_sale_change(previous, current):
    """
    Return True ONLY when a brand has a significant sale event worth notifying:
      1. Brand newly entered an active sale (was inactive before) with >=20% off or >=15 sale products.
      2. Brand's max discount jumped upward by >=10 percentage points into a higher 10% tier.
    Minor 1-4% fluctuations, product count changes (e.g. 771 -> 773), discount drops when a single item sells out,
    or homepage heading edits will update the dashboard silently without triggering notifications.
    """
    if not current or not current.get("active"):
        return False
    curr_disc = max_discount_percent(current.get("discounts", []))
    curr_count = current.get("sale_product_count") or current.get("product_count") or 0

    if not previous or not isinstance(previous, dict):
        return curr_disc >= 20 or curr_count >= 15

    was_active = bool(previous.get("active"))
    prev_disc = max_discount_percent(previous.get("discounts", []))

    if not was_active:
        return curr_disc >= 20 or curr_count >= 15

    # Both previous and current are active: require a significant upward jump (>=10% and higher tier bucket)
    if (curr_disc - prev_disc) >= 10 and discount_tier_bucket(curr_disc) > discount_tier_bucket(prev_disc):
        return True

    return False


def run(config_path, state_path, telegram_config, force_alert=False, links_config=DEFAULT_LINKS_CONFIG):
    config = load_json(config_path)
    watched_links = load_json(links_config) if Path(links_config).expanduser().exists() else {"links": []}
    old_state = load_json(state_path) if state_path.exists() else {}
    new_state = dict(old_state)
    checked_at = datetime.now(timezone.utc).isoformat()
    alerts = []
    statuses = []
    link_events = []
    sent = load_sent_alerts()
    alerted_brands_this_run = set()

    tracked_names = [b["name"] for b in config["brands"] if "Tijara" not in b["name"]]
    tracked_norm_keys = {normalize_brand_key(n) for n in tracked_names}

    # Brand Tijara scan: update dashboard state every run; alert only on significant new/jumped deals for non-duplicate brands
    try:
        top_deals = scan_tijara_top_deals(tracked_names)
        current_deals = {slug: (display, pct) for display, pct, slug in top_deals}
        previous_deals = old_state.get("tijara_top_deals", {})
        if not isinstance(previous_deals, dict):
            previous_deals = {}
        if top_deals:
            for display, pct, slug in top_deals:
                bkey = normalize_brand_key(display)
                # Tracked brands are checked directly below; avoid double-alerting via aggregator + direct website
                if bkey in tracked_norm_keys and not force_alert:
                    continue
                prev_entry = previous_deals.get(slug)
                prev_pct = prev_entry[1] if isinstance(prev_entry, (list, tuple)) and len(prev_entry) >= 2 else None
                sig_jump = (prev_pct is None and pct >= 50) or (prev_pct is not None and (pct - prev_pct) >= 10)
                if (sig_jump or force_alert) and bkey not in alerted_brands_this_run:
                    tier_key = f"sig_sale::{bkey}::tier_{discount_tier_bucket(pct)}"
                    if force_alert or not is_duplicate(tier_key, sent):
                        alerted_brands_this_run.add(bkey)
                        alerts.insert(0, f"TOP DEAL: {display} — {pct}% off (via Brand Tijara)\nhttps://www.brandtijara.com/brands-on-sale")
            statuses.append(f"Brand Tijara: {len(top_deals)} brand(s) with >=50% off")
        else:
            statuses.append("Brand Tijara: no brand at >=50% off")
        new_state["tijara_top_deals"] = current_deals
    except Exception as error:
        statuses.append(f"Brand Tijara scan: ERROR — {error}")

    # Salesiren.pk scan: update dashboard state every run; alert only on significant new/jumped deals
    try:
        salesiren_deals = scan_salesiren_top_deals()
        current_salesiren = {slug: (display, pct, upcoming) for display, pct, slug, upcoming in salesiren_deals}
        previous_salesiren = old_state.get("salesiren_top_deals", {})
        if not isinstance(previous_salesiren, dict):
            previous_salesiren = {}
        if salesiren_deals:
            for display, pct, slug, upcoming in salesiren_deals:
                bkey = normalize_brand_key(display)
                if bkey in tracked_norm_keys and not upcoming and not force_alert:
                    continue
                prev_entry = previous_salesiren.get(slug)
                prev_pct = prev_entry[1] if isinstance(prev_entry, (list, tuple)) and len(prev_entry) >= 2 else None
                prev_upcoming = bool(prev_entry[2]) if isinstance(prev_entry, (list, tuple)) and len(prev_entry) >= 3 else None
                sig_jump = (prev_pct is None and pct >= 50) or (prev_pct is not None and (pct - prev_pct) >= 10) or (upcoming and not prev_upcoming)
                if (sig_jump or force_alert) and bkey not in alerted_brands_this_run:
                    tier_key = f"sig_sale::{bkey}::tier_{discount_tier_bucket(pct)}::up_{int(upcoming)}"
                    if force_alert or not is_duplicate(tier_key, sent):
                        alerted_brands_this_run.add(bkey)
                        if upcoming:
                            alerts.insert(0, f"TOP DEAL: {display} — {pct}% off (via Sale Siren - COMING SOON)\nhttps://salesiren.pk/")
                        else:
                            alerts.insert(0, f"TOP DEAL: {display} — {pct}% off (via Sale Siren)\nhttps://salesiren.pk/")
            statuses.append(f"Sale Siren: {len(salesiren_deals)} brand(s) with >=50% off")
        else:
            statuses.append("Sale Siren: no brand at >=50% off")
        new_state["salesiren_top_deals"] = current_salesiren

        tracked_on_salesiren = extract_salesiren_tracked_brands(tracked_names)
        if tracked_on_salesiren:
            statuses.append(f"Sale Siren tracked brands: {len(tracked_on_salesiren)} — {', '.join(tracked_on_salesiren)}")
        else:
            statuses.append("Sale Siren tracked brands: none matched")

        # Check upcoming sales for tracked brands on salesiren.pk
        upcoming_brands = scan_salesiren_upcoming(tracked_names)
        prev_upcoming_brands = set(old_state.get("salesiren_upcoming_brands") or [])
        if upcoming_brands:
            for ub in upcoming_brands:
                bkey = normalize_brand_key(ub)
                if (ub not in prev_upcoming_brands or force_alert) and bkey not in alerted_brands_this_run:
                    up_key = f"sig_upcoming::{bkey}"
                    if force_alert or not is_duplicate(up_key, sent):
                        alerted_brands_this_run.add(bkey)
                        alerts.insert(0, f"COMING SOON: {ub} upcoming sale detected (via Sale Siren)\nhttps://salesiren.pk/")
            statuses.append(f"Sale Siren upcoming: {len(upcoming_brands)} brand(s) — {', '.join(upcoming_brands)}")
        else:
            statuses.append("Sale Siren upcoming: no tracked brands have upcoming sales")
        new_state["salesiren_upcoming_brands"] = upcoming_brands
    except Exception as error:
        statuses.append(f"Sale Siren scan: ERROR — {error}")

    for brand in config["brands"]:
        name = brand["name"]
        previous = old_state.get(name)
        try:
            result, final_url = check_brand(brand["url"], brand.get("facebook_page"))
            new_state[name] = {**result, "url": final_url, "checked_at": checked_at}
            status = "ACTIVE" if result["active"] else "inactive"
            statuses.append(f"{name}: {status} ({result['summary']})")

            if "Tijara" in name:
                continue

            bkey = normalize_brand_key(name)
            disc = max_discount_percent(result.get("discounts", []))
            tier_key = f"sig_sale::{bkey}::tier_{discount_tier_bucket(disc)}"
            bucket_14d = int(time.time() // (14 * 86400))

            # 1. Standard sale activation / >=10% tier jump (21-day TTL so new seasonal sales aren't permanently muted)
            if is_significant_brand_sale_change(previous, result) or force_alert:
                if bkey not in alerted_brands_this_run and (force_alert or not is_duplicate(tier_key, sent, ttl_days=21)):
                    alerted_brands_this_run.add(bkey)
                    sale_count = result.get("sale_product_count") or result.get("product_count") or 0
                    count_info = f" ({sale_count} products on sale)" if sale_count > 0 else ""
                    if disc >= 60:
                        alerts.insert(0, f"TOP DEAL: {name} — {disc:.0f}% off{count_info}!\n{result['summary']}\n{final_url}")
                    elif disc > 0:
                        alerts.append(f"{name} Sale: Up to {disc:.0f}% off{count_info}\n{result['summary']}\n{final_url}")
                    else:
                        alerts.append(f"{name} has a new sale active{count_info}\n{result['summary']}\n{final_url}")
            elif result.get("active"):
                is_duplicate(tier_key, sent)

            # 2. Major sale catalog surge (catches new storewide sales launching on brands that already kept clearance items active)
            if is_sale_catalog_surge(previous, result):
                prev_cnt = int((previous or {}).get("sale_product_count") or (previous or {}).get("product_count") or 0)
                curr_cnt = int(result.get("sale_product_count") or result.get("product_count") or 0)
                surge_key = f"sig_surge::{bkey}::{bucket_14d}"
                if bkey not in alerted_brands_this_run and (force_alert or not is_duplicate(surge_key, sent)):
                    alerted_brands_this_run.add(bkey)
                    fb_note = ""
                    fb_posts = result.get("facebook_posts") or []
                    if fb_posts:
                        fb_note = f"\nFB: {fb_posts[0].get('message', '')[:200]}"
                    disc_label = f" (up to {disc:.0f}% off)" if disc > 0 else ""
                    alerts.insert(
                        0,
                        f"SALE LAUNCH: {name} — {prev_cnt} -> {curr_cnt} products on sale{disc_label}!"
                        f"{fb_note}\n{result['summary']}\n{final_url}",
                    )

            # 3. Dedicated alert pipeline for brand-new Facebook sale launch posts (last 48h, max 1 alert per brand/tier/14d)
            fb_posts = result.get("facebook_posts") or []
            prev_fb_sigs = {
                (int(p.get("created_time") or 0), " ".join((p.get("message") or "").split())[:60].lower())
                for p in ((previous or {}).get("facebook_posts") or [])
                if isinstance(p, dict)
            }
            now_ts = time.time()
            for fbp in fb_posts:
                if not isinstance(fbp, dict):
                    continue
                fp_ts = int(fbp.get("created_time") or 0)
                fp_msg = str(fbp.get("message") or "").strip()
                if not fp_msg:
                    continue
                fp_sig = (fp_ts, " ".join(fp_msg.split())[:60].lower())
                if fp_sig in prev_fb_sigs and not force_alert:
                    continue
                if fp_ts and (now_ts - fp_ts) > 48 * 3600 and not force_alert:
                    continue
                fp_discs = fbp.get("discounts") or []
                fp_max_disc = max_discount_percent(fp_discs)
                has_launch_phrase = bool(SALE_LAUNCH_RE.search(fp_msg))
                if not (has_launch_phrase or fp_max_disc >= 20):
                    continue
                fb_key = f"sig_fb_sale::{bkey}::tier_{discount_tier_bucket(fp_max_disc)}::{bucket_14d}"
                if bkey in alerted_brands_this_run:
                    is_duplicate(fb_key, sent)
                    continue
                if force_alert or not is_duplicate(fb_key, sent):
                    alerted_brands_this_run.add(bkey)
                    fp_label = f" — {', '.join(fp_discs[:2])}" if fp_discs else ""
                    alerts.insert(
                        0,
                        f"SALE LAUNCH: {name}{fp_label} (Facebook)\n{fp_msg[:260]}\n{final_url}",
                    )
                    break

            # Separate alert pipeline for card/bank-specific promos (e.g. PayPak, HBL, Meezan, Alfalah)
            # so a new card offer notifies even if the brand already had an active storewide sale.
            card_promos = result.get("card_promos") or []
            prev_cards_map = {
                str(cp.get("provider", "")).lower(): cp
                for cp in ((previous or {}).get("card_promos") or [])
                if isinstance(cp, dict) and cp.get("provider")
            }
            for cp in card_promos:
                prov = str(cp.get("provider") or "").strip()
                prov_key = prov.lower()
                if not prov_key:
                    continue
                cp_pct = float(cp.get("discount_pct") or 0)
                prev_cp = prev_cards_map.get(prov_key)
                prev_cp_pct = float(prev_cp.get("discount_pct") or 0) if prev_cp else 0
                is_sig_card = (prev_cp is None) or (
                    (cp_pct - prev_cp_pct) >= 10
                    and discount_tier_bucket(cp_pct) > discount_tier_bucket(prev_cp_pct)
                )
                card_key = f"sig_card_promo::{bkey}::{prov_key}::tier_{discount_tier_bucket(cp_pct)}"
                if is_sig_card or force_alert:
                    if force_alert or not is_duplicate(card_key, sent):
                        alerts.insert(
                            0,
                            f"CARD PROMO: {name} — {cp.get('details', f'{cp_pct:.0f}% off with {prov}')}\n"
                            f"{cp.get('excerpt', result['summary'])}\n{final_url}",
                        )
                else:
                    is_duplicate(card_key, sent)
        except Exception as error:
            statuses.append(f"{name}: ERROR — {error}")
    for link in watched_links.get("links", []):
        url = link["url"]
        name = link.get("name") or urlsplit(url).netloc.removeprefix("www.")
        state_key = f"link::{name}"
        previous = old_state.get(state_key)
        try:
            if link.get("mode") == "price":
                result, final_url = check_price(url)
            else:
                result, final_url = check_brand(url)
            new_state[state_key] = {**result, "url": final_url, "checked_at": checked_at}
            if link.get("mode") == "price":
                changed = bool(previous and result["fingerprint"] != previous.get("fingerprint"))
                statuses.append(f"{name} price: {result['price']} ({'CHANGED' if changed else 'unchanged'})")
                if changed or force_alert:
                    old_price = previous.get("price") if previous else None
                    change = f"Price changed: {old_price} → {result['price']}" if old_price else f"Baseline price: {result['price']}"
                    alerts.append(f"{name} price update\n{change}\n{final_url}")
            else:
                changes = describe_link_changes(previous, result, url, final_url)
                changed = bool(previous and result["content_fingerprint"] != previous.get("content_fingerprint"))
                statuses.append(f"{name} link: {'CHANGED' if changed else 'unchanged'}")
                event_status = "changed" if previous and changed else ("baseline" if not previous else "unchanged")
                if previous is None or changed:
                    link_events.append({
                        "id": hashlib.sha256(f"{state_key}:{checked_at}".encode()).hexdigest()[:16],
                        "source": "link",
                        "mode": "price" if link.get("mode") == "price" else "content",
                        "name": name,
                        "url": final_url,
                        "status": event_status,
                        "summary": result.get("summary", ""),
                        "changes": changes,
                        "checked_at": checked_at,
                    })
                if changed or force_alert:
                    alerts.append(f"{name} link changed\n" + "\n".join(changes) + f"\n{final_url}")
        except Exception as error:
            statuses.append(f"{name} link: ERROR — {error}")

    save_state(new_state, state_path)
    public_sale_state = BASE_DIR / "public" / "sale_state.json"
    if public_sale_state.parent.exists():
        save_state(new_state, public_sale_state)
    if link_events:
        save_history(DEFAULT_LINK_HISTORY, link_events)
    print(f"Pakistan sale monitor — {checked_at}\n" + "\n".join(statuses))
    # Deduplicate: only send alerts not seen before; do not send anything if no significant new sale or change is detected
    new_alerts = [a for a in alerts if not is_duplicate(a, sent)]
    if new_alerts:
        print(f"New alerts: {len(new_alerts)} (skipped {len(alerts) - len(new_alerts)} duplicates)")
        print(send_telegram("\n\n".join(new_alerts), telegram_config))
        print(send_android_notifications(new_alerts))
        try:
            print(send_ntfy_alerts(new_alerts))
            ntfy_ok = True
        except Exception as error:
            print(f"ntfy delivery failed: {error}")
            ntfy_ok = False
        try:
            print(send_discord_alerts(new_alerts))
            discord_ok = True
        except Exception as error:
            print(f"Discord delivery failed: {error}")
            discord_ok = False
        if not ntfy_ok:
            raise SystemExit("ntfy delivery did not complete")
        if not discord_ok:
            raise SystemExit("Discord delivery did not complete")
        # Only mark alerts as sent after delivery actually succeeded,
        # otherwise a transient network failure would permanently suppress them.
        save_sent_alerts(sent)
    else:
        save_sent_alerts(sent)


def main():
    parser = argparse.ArgumentParser(description="Check Pakistani brand pages for sales.")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--links-config", default=str(DEFAULT_LINKS_CONFIG))
    parser.add_argument("--state", default=str(DEFAULT_STATE))
    parser.add_argument("--telegram-config", default="~/.codex/telegram-bridge.json")
    parser.add_argument("--force-alert", action="store_true")
    parser.add_argument("--test-telegram", action="store_true")
    arguments = parser.parse_args()
    if arguments.test_telegram:
        print(send_telegram(
            "✅ Pakistan sale monitor Telegram test",
            arguments.telegram_config,
        ))
        return
    run(
        arguments.config,
        Path(arguments.state).expanduser(),
        arguments.telegram_config,
        arguments.force_alert,
        Path(arguments.links_config).expanduser(),
    )


if __name__ == "__main__":
    main()
