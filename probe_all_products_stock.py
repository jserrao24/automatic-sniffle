#!/usr/bin/env python3
"""
probe_all_products_stock.py

Farm Link Hawaiʻi - Full Site Inventory & Restock Tracker (All Items)

FEATURES
--------
1. Paginates through the entire Shopify /products.json catalog (all 2,100+ items).
2. Preserves the Shopify product_type as the category (defaults to UNCLASSIFIED).
3. Tracks every Shopify variant independently.
4. Skips live HTML fetches when /products.json confirms available is False (units=0, SOLD_OUT)
   to keep runtime fast (~8-15 min) and prevent rate-limit blocks.
5. Inspects live HTML product pages for all in-stock variants to capture exact order ceilings.
6. Detects SOLD_OUT, RESTOCKED, RELISTED, and DELISTED transitions.
7. Maintains historical sellout/restock counts, timeline CSV, event ledger, and JSON state.
8. Records exact inspection timestamps in Hawaii Standard Time (HST) safely without system timezone dependencies.
9. Preserves records when a product page cannot be inspected or catalog scan is incomplete.

INSTALL:
    pip install requests beautifulsoup4

RUN:
    python probe_all_products_stock.py
"""

import os
import csv
import json
import time
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

# =========================================================
# 1. CONFIGURATION
# =========================================================

BASE_URL = "https://farmlinkhawaii.com"
DATA_DIR = "data"

TIMELINE_CSV = os.path.join(DATA_DIR, "all_products_timeline.csv")
EVENTS_CSV = os.path.join(DATA_DIR, "all_products_events.csv")
STATE_FILE = os.path.join(DATA_DIR, "all_products_state.json")

MAX_PAGES = 100
REQUEST_TIMEOUT = 20

CATALOG_DELAY = 1.0
PRODUCT_DELAY = 1.5

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}

# =========================================================
# 2. HAWAII TIMESTAMPS (SAFE UTC-10 CALCULATION)
# =========================================================

def get_hst_timestamps():
    """Returns full and column timestamps in Hawaii Standard Time (UTC-10)."""
    # Hawaii is always exactly UTC-10 (No DST)
    hst_now = datetime.now(timezone.utc) - timedelta(hours=10)
    full_ts = hst_now.strftime("%Y-%m-%d %H:%M:%S HST")
    col_ts = hst_now.strftime("%Y-%m-%d %H:%M:%S")
    return full_ts, col_ts

# =========================================================
# 3. HTTP SESSION
# =========================================================

SESSION = requests.Session()
SESSION.headers.update(HEADERS)

def safe_get(url, timeout=REQUEST_TIMEOUT):
    """Requests a webpage with automatic rate-limit handling and exponential backoff."""
    max_attempts = 6

    for attempt in range(max_attempts):
        try:
            response = SESSION.get(url, timeout=timeout)

            if response.status_code == 429 or response.status_code >= 500:
                retry_after = response.headers.get("Retry-After")
                if retry_after:
                    try:
                        wait_time = float(retry_after)
                    except ValueError:
                        wait_time = 30 * (2 ** attempt)
                else:
                    wait_time = 30 * (2 ** attempt)

                wait_time = min(wait_time, 300)
                print(
                    f"\n⏳ Server returned {response.status_code}. "
                    f"Waiting {wait_time:.0f}s before retry {attempt + 1}/{max_attempts}..."
                )
                time.sleep(wait_time)
                continue

            response.raise_for_status()
            return response

        except requests.RequestException as error:
            if attempt == max_attempts - 1:
                raise
            wait_time = min(30 * (2 ** attempt), 300)
            print(f"\n⚠️ Request failed: {error}\nRetrying in {wait_time}s...")
            time.sleep(wait_time)

    raise requests.RequestException(f"Unable to retrieve {url} after retries.")

# =========================================================
# 4. FETCH ENTIRE CATALOG (ALL ITEMS)
# =========================================================

def fetch_all_products():
    """Paginates through Shopify's /products.json endpoint without category filtering."""
    all_products = []
    page = 1
    catalog_complete = False

    print("🔎 Scanning entire Farm Link Hawaiʻi product catalog...")

    while page <= MAX_PAGES:
        url = f"{BASE_URL}/products.json?limit=250&page={page}"
        try:
            response = safe_get(url, timeout=REQUEST_TIMEOUT)
            items = response.json().get("products", [])

            if not items:
                catalog_complete = True
                break

            for product in items:
                raw_type = (product.get("product_type") or "").strip()
                product["_tracked_category"] = raw_type if raw_type else "UNCLASSIFIED"
                all_products.append(product)

            print(f"   Page {page}: {len(items)} products scanned | Total: {len(all_products)}")
            page += 1
            time.sleep(CATALOG_DELAY)

        except Exception as error:
            print(f"⚠️ Catalog error on page {page}: {error}")
            break

    if page > MAX_PAGES:
        print("⚠️ Maximum page limit reached. Catalog completeness is not confirmed.")

    print(f"\n✅ Found {len(all_products)} total products across {page - 1} pages.")

    if not catalog_complete:
        print("⚠️ Catalog scan incomplete. Delisting detection will be disabled.")

    return all_products, catalog_complete

# =========================================================
# 5. LOAD AND SAVE STATE
# =========================================================

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as file:
                return json.load(file)
        except Exception as error:
            print(f"⚠️ Could not load state file: {error}")
    return {}

def save_state(state):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as file:
        json.dump(state, file, indent=2, ensure_ascii=False)

# =========================================================
# 6. INSPECT PRODUCT STOCK (WITH INTELLIGENT FAST-PATH)
# =========================================================

def inspect_product_variant(product, variant, category):
    """
    Inspects a specific Shopify variant.
    Returns (result_dict, did_http_request_bool).
    """
    title = product.get("title", "").strip()
    variant_title = (variant.get("title") or "").strip()
    if variant_title and variant_title.lower() != "default title":
        full_title = f"{title} ({variant_title})"
    else:
        full_title = title

    vendor = (product.get("vendor") or "Unknown Vendor").strip()
    handle = product.get("handle")
    variant_id = str(variant.get("id", ""))
    price = float(variant.get("price") or 0)
    url = f"{BASE_URL}/products/{handle}?variant={variant_id}"

    result = {
        "variant_id": variant_id,
        "title": full_title,
        "vendor": vendor,
        "category": category,
        "price": price,
        "units": None,
        "units_basis": "NOT_DISCLOSED",
        "status": "UNKNOWN",
        "url": url,
    }

    variant_available = variant.get("available")

    # Fast-path: skip HTML fetch when Shopify JSON already confirms sold out.
    if variant_available is False:
        result["units"] = 0
        result["units_basis"] = "CATALOG_UNAVAILABLE"
        result["status"] = "SOLD_OUT"
        return result, False

    try:
        response = safe_get(url, timeout=REQUEST_TIMEOUT)
        soup = BeautifulSoup(response.text, "html.parser")

        qty_input = soup.select_one(
            'input.quantity__input[data-max], '
            'input[name="quantity"][max], '
            'input.quantity__input'
        )

        raw_max = None
        if qty_input:
            raw_max = qty_input.get("data-max") or qty_input.get("max")

        max_units = None
        if raw_max is not None:
            try:
                max_units = int(raw_max)
            except (ValueError, TypeError):
                max_units = None

        button = soup.select_one(
            'button[name="add"], '
            '.product-form__submit, '
            'button[type="submit"]'
        )
        button_text = button.get_text(" ", strip=True).lower() if button else ""
        button_disabled = button.has_attr("disabled") if button else False

        if max_units is not None:
            if max_units > 0:
                result["units"] = max_units
                result["units_basis"] = "ORDER_CEILING"
                result["status"] = "IN_STOCK"
            else:
                result["units"] = 0
                result["units_basis"] = "ORDER_CEILING"
                result["status"] = "SOLD_OUT"
        elif "sold out" in button_text:
            result["units"] = 0
            result["status"] = "SOLD_OUT"
        elif variant_available is True:
            result["status"] = "IN_STOCK"
        elif button and not button_disabled and "add to cart" in button_text:
            result["status"] = "IN_STOCK"
        else:
            result["status"] = "UNKNOWN"

        return result, True

    except Exception as error:
        print(f"⚠️ Inspection failed: {full_title} (Variant {variant_id}): {error}")
        return None, True

# =========================================================
# 7. APPEND INVENTORY EVENTS
# =========================================================

EVENT_HEADERS = [
    "timestamp",
    "variant_id",
    "product",
    "vendor",
    "category",
    "event",
    "previous_status",
    "new_status",
    "units",
    "price",
    "url",
]

def record_event(item, timestamp, event, previous_status, new_status):
    os.makedirs(DATA_DIR, exist_ok=True)
    file_exists = os.path.exists(EVENTS_CSV)

    with open(EVENTS_CSV, "a", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=EVENT_HEADERS)

        if not file_exists:
            writer.writeheader()

        writer.writerow({
            "timestamp": timestamp,
            "variant_id": item.get("variant_id", ""),
            "product": item.get("title", ""),
            "vendor": item.get("vendor", ""),
            "category": item.get("category", ""),
            "event": event,
            "previous_status": previous_status,
            "new_status": new_status,
            "units": item.get("units") if item.get("units") is not None else "",
            "price": f'{item.get("price", 0):.2f}',
            "url": item.get("url", ""),
        })

# =========================================================
# 8. UPDATE TIMELINE AND DETECT TRANSITIONS
# =========================================================

BASE_HEADERS = [
    "variant_id",
    "product",
    "category",
    "vendor",
    "current_price",
    "current_units",
]