
#!/usr/bin/env python3
"""
probe_fresh_produce_stock.py

Farm Link Hawaiʻi - Fresh Produce Inventory & Restock Tracker

FEATURES
--------
1. Paginates through the entire Shopify /products.json catalog.
2. Identifies fresh fruits and vegetables.
3. Keeps uncertain fresh produce in UNCLASSIFIED for review.
4. Tracks every Shopify variant independently.
5. Inspects live product pages for quantity limits.
6. Records prices and available order ceilings.
7. Detects SOLD_OUT and RESTOCKED transitions.
8. Maintains historical sellout and restock counts.
9. Records exact inspection timestamps in Hawaii Standard Time.
10. Maintains a historical CSV snapshot and event ledger.
11. Preserves records when a product page cannot be inspected.
12. Identifies delisted products without deleting their history.

INSTALL:
    pip install requests beautifulsoup4

RUN:
    python probe_fresh_produce_stock.py
"""

import os
import csv
import json
import re
import time

from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup


# =========================================================
# 1. CONFIGURATION
# =========================================================

BASE_URL = "https://farmlinkhawaii.com"

DATA_DIR = "data"

TIMELINE_CSV = os.path.join(
    DATA_DIR, "fresh_produce_timeline.csv"
)

EVENTS_CSV = os.path.join(
    DATA_DIR, "fresh_produce_events.csv"
)

STATE_FILE = os.path.join(
    DATA_DIR, "fresh_produce_state.json"
)

MAX_PAGES = 100
REQUEST_TIMEOUT = 20

CATALOG_DELAY = 1.0
PRODUCT_DELAY = 2.0

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}


# =========================================================
# 2. PRODUCT CLASSIFICATION
# =========================================================

FRUITS = [
    "apple", "apples",
    "avocado", "avocados",
    "banana", "bananas",
    "berries", "berry",
    "blackberry", "blueberry", "blueberries",
    "cantaloupe", "cherry", "cherries",
    "coconut", "coconuts",
    "dragon fruit", "dragonfruit",
    "durian",
    "fig", "figs",
    "grapefruit", "grapes",
    "guava", "guavas",
    "jackfruit",
    "lemon", "lemons",
    "lime", "limes",
    "lychee", "lychees",
    "mandarin", "mango", "mangoes", "mangos",
    "melon", "melons",
    "orange", "oranges",
    "papaya", "papayas",
    "passion fruit",
    "peach", "peaches",
    "pear", "pears",
    "persimmon",
    "pineapple", "pineapples",
    "plum", "plums",
    "pomegranate",
    "rambutan",
    "starfruit",
    "strawberry", "strawberries",
    "tangerine",
    "watermelon"
]

VEGETABLES = [
    "artichoke",
    "asparagus",
    "beans", "bean",
    "beet", "beets",
    "bell pepper", "peppers", "pepper",
    "bok choy",
    "broccoli",
    "brussels sprouts",
    "cabbage",
    "carrot", "carrots",
    "cauliflower",
    "celery",
    "chard",
    "chayote",
    "collard greens",
    "corn",
    "cucumber", "cucumbers",
    "daikon",
    "eggplant", "eggplants",
    "garlic",
    "ginger",
    "green onion", "green onions",
    "kale",
    "kohlrabi",
    "lettuce",
    "okra",
    "onion", "onions",
    "parsnip",
    "potato", "potatoes",
    "pumpkin",
    "radish", "radishes",
    "spinach",
    "squash",
    "sweet potato", "sweet potatoes",
    "taro",
    "tomato", "tomatoes",
    "turnip",
    "yam", "yams",
    "zucchini"
]

# These are retained for review rather than discarded.
SPECIALTY_PRODUCE = [
    "microgreen", "microgreens",
    "sprout", "sprouts",
    "mushroom", "mushrooms",
    "edible flower", "edible flowers",
    "basil", "cilantro",
    "parsley", "mint",
    "rosemary", "thyme",
    "dill", "oregano",
    "tendril", "tendrils",
    "shoot", "shoots",
    "herb", "herbs"
]

# Products that should not be treated as fresh produce.

EXCLUDE = [
    # Prepared foods
    "bread", "bakery", "baked",
    "cake", "cakes", "polenta",
    "pastry", "stew", "soup",
    "sauce", "salsa", "curry",
    "jam", "jammy", "jelly", "preserve",
    "pickle", "pickled",
    "dried", "dehydrated",
    "powder", "seasoning",
    "tea", "juice", "smoothie",
    "frozen", "cooked", "prepared",
    "snack", "snacks", "chips",
    "cookie", "cookies", "bites",
    "spread", "dip",

    # Non-food merchandise
    "soap", "towel", "oven mitt",
    "pot holder", "mitt", "wraps",

    # Seeds and gardening products
    "seed", "seeds",
    "seedling", "seedlings",
    "plant starts",

    # Other food categories
    "meat", "beef", "pork", "chicken",
    "seafood", "fish",
    "milk", "cheese", "yogurt", "butter",
    "flour", "rice", "noodle",
    "coffee", "chocolate", "honey"
]



def normalize_text(value):
    """Normalize product text for keyword matching."""

    return re.sub(
        r"[^a-z0-9]+",
        " ",
        str(value or "").lower()
    ).strip()


def contains_term(text, terms):
    """Check for whole-word or phrase matches."""

    padded = " " + normalize_text(text) + " "

    for term in terms:
        normalized_term = normalize_text(term)

        if not normalized_term:
            continue

        if f" {normalized_term} " in padded:
            return True

    return False


def classify_product(product):
    """
    Returns:
        FRUIT
        VEGETABLE
        UNCLASSIFIED
        None (not a produce candidate)
    """

    title = product.get("title", "")

    product_type = product.get("product_type", "")

    tags = product.get("tags", [])

    if isinstance(tags, list):
        tags = " ".join(tags)

    search_text = " ".join([
        title,
        product_type,
        str(tags)
    ])

    # Exclude prepared and non-produce products.
    if contains_term(search_text, EXCLUDE):
        return None

    # Explicit classifications first.
    if contains_term(search_text, FRUITS):
        return "FRUIT"

    if contains_term(search_text, VEGETABLES):
        return "VEGETABLE"

    # Specialty fresh produce goes into review.
    if contains_term(search_text, SPECIALTY_PRODUCE):
        return "UNCLASSIFIED"

    # Broad Shopify product types.
    if contains_term(
        normalize_text(product_type) + " " + str(tags),
        ["fresh produce", "fruit", "fruits", "vegetable", "vegetables"]
    ):
        return "UNCLASSIFIED"

    return None


# =========================================================
# 3. HAWAII TIMESTAMPS
# =========================================================

def get_hst_timestamps():
    """Returns full and column timestamps in Hawaii time."""

    now = datetime.now(
        ZoneInfo("Pacific/Honolulu")
    )

    full_ts = now.strftime(
        "%Y-%m-%d %H:%M:%S HST"
    )

    # Include seconds to prevent column collisions.
    col_ts = now.strftime(
        "%Y-%m-%d %H:%M:%S"
    )

    return full_ts, col_ts


# =========================================================
# 4. HTTP SESSION
# =========================================================


SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def safe_get(url, timeout=REQUEST_TIMEOUT):
    """
    Requests a webpage with automatic rate-limit handling.

    HTTP 429 and server errors trigger exponential backoff.
    Respects the server's Retry-After header when provided.
    """

    max_attempts = 6

    for attempt in range(max_attempts):

        try:

            response = SESSION.get(
                url,
                timeout=timeout
            )

            if response.status_code == 429 or response.status_code >= 500:

                retry_after = response.headers.get(
                    "Retry-After"
                )

                if retry_after:

                    try:
                        wait_time = float(retry_after)
                    except ValueError:
                        wait_time = 30 * (2 ** attempt)

                else:

                    wait_time = 30 * (2 ** attempt)

                wait_time = min(wait_time, 300)

                print(
                    f"\n⏳ Server returned "
                    f"{response.status_code}. "
                    f"Waiting {wait_time:.0f} seconds "
                    f"before retry {attempt + 1}/{max_attempts}..."
                )

                time.sleep(wait_time)

                continue

            response.raise_for_status()

            return response

        except requests.RequestException as error:

            if attempt == max_attempts - 1:

                raise

            wait_time = min(
                30 * (2 ** attempt),
                300
            )

            print(
                f"\n⚠️ Request failed: {error}"
                f"\nRetrying in {wait_time} seconds..."
            )

            time.sleep(wait_time)

    raise requests.RequestException(
        f"Unable to retrieve {url} after retries."
    )


# =========================================================
# 5. FETCH ENTIRE PRODUCT CATALOG
# =========================================================

def fetch_all_fresh_produce():
    """
    Paginates through Shopify's products.json endpoint.

    Returns:
        matched_products
        catalog_complete
    """

    matched = []

    page = 1
    catalog_complete = False

    print(
        "🔎 Scanning Farm Link Hawaiʻi product catalog..."
    )

    while page <= MAX_PAGES:

        url = (
            f"{BASE_URL}/products.json"
            f"?limit=250&page={page}"
        )

        try:

            response = safe_get(
                url,
                timeout=REQUEST_TIMEOUT
            )

            response.raise_for_status()

            items = response.json().get(
                "products", []
            )

            if not items:
                catalog_complete = True
                break

            for product in items:

                category = classify_product(product)

                if category is None:
                    continue

                product["_tracked_category"] = category

                matched.append(product)

            print(
                f"   Page {page}: "
                f"{len(items)} products scanned | "
                f"{len(matched)} produce matches"
            )

            page += 1

            time.sleep(CATALOG_DELAY)

        except Exception as error:

            print(
                f"⚠️ Catalog error on page {page}: "
                f"{error}"
            )

            break

    if page > MAX_PAGES:
        print(
            "⚠️ Maximum page limit reached. "
            "Catalog completeness is not confirmed."
        )

    print(
        f"\n✅ Found {len(matched)} fresh produce "
        f"products across {page - 1} pages."
    )

    if not catalog_complete:
        print(
            "⚠️ Catalog scan incomplete. "
            "Delisting detection will be disabled."
        )

    return matched, catalog_complete


# =========================================================
# 6. LOAD AND SAVE STATE
# =========================================================

def load_state():

    if os.path.exists(STATE_FILE):

        try:

            with open(
                STATE_FILE,
                "r",
                encoding="utf-8"
            ) as file:

                return json.load(file)

        except Exception as error:

            print(
                f"⚠️ Could not load state file: {error}"
            )

    return {}


def save_state(state):

    os.makedirs(
        DATA_DIR,
        exist_ok=True
    )

    with open(
        STATE_FILE,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            state,
            file,
            indent=2,
            ensure_ascii=False
        )


# =========================================================
# 7. INSPECT PRODUCT STOCK
# =========================================================

def inspect_product_variant(product, variant, category):
    """
    Inspects a specific Shopify variant.

    The quantity maximum is recorded as an order ceiling.
    It is not assumed to be the farm's actual inventory.
    """

    title = product.get("title", "").strip()

    vendor = (
        product.get("vendor") or "Unknown Farm"
    ).strip()

    handle = product.get("handle")

    variant_id = str(
        variant.get("id", "")
    )

    price = float(
        variant.get("price") or 0
    )

    url = (
        f"{BASE_URL}/products/{handle}"
        f"?variant={variant_id}"
    )

    result = {
        "variant_id": variant_id,
        "title": title,
        "vendor": vendor,
        "category": category,
        "price": price,
        "units": None,
        "units_basis": "NOT_DISCLOSED",
        "status": "UNKNOWN",
        "url": url
    }

    try:

        response = safe_get(
            url,
            timeout=REQUEST_TIMEOUT
        )

        response.raise_for_status()

        soup = BeautifulSoup(
            response.text,
            "html.parser"
        )

        # Look for quantity input.
        qty_input = soup.select_one(
            'input.quantity__input[data-max], '
            'input[name="quantity"][max], '
            'input.quantity__input'
        )

        raw_max = None

        if qty_input:

            raw_max = (
                qty_input.get("data-max")
                or qty_input.get("max")
            )

        max_units = None

        if raw_max is not None:

            try:

                max_units = int(raw_max)

            except (ValueError, TypeError):

                max_units = None

        # Look for add-to-cart button.
        button = soup.select_one(
            'button[name="add"], '
            '.product-form__submit, '
            'button[type="submit"]'
        )

        button_text = (
            button.get_text(
                " ",
                strip=True
            ).lower()
            if button else ""
        )

        button_disabled = (
            button.has_attr("disabled")
            if button else False
        )

        # Determine availability.
        variant_available = variant.get(
            "available"
        )

        if max_units is not None:

            if max_units > 0:

                result["units"] = max_units
                result["units_basis"] = "ORDER_CEILING"
                result["status"] = "IN_STOCK"

            else:

                result["units"] = 0
                result["units_basis"] = "ORDER_CEILING"
                result["status"] = "SOLD_OUT"

        elif variant_available is False:

            result["units"] = 0
            result["units_basis"] = "NOT_DISCLOSED"
            result["status"] = "SOLD_OUT"

        elif "sold out" in button_text:

            result["units"] = 0
            result["status"] = "SOLD_OUT"

        elif variant_available is True:

            result["status"] = "IN_STOCK"

        elif (
            button
            and not button_disabled
            and "add to cart" in button_text
        ):

            result["status"] = "IN_STOCK"

        else:

            # Do not assume an ambiguous page means sold out.
            result["status"] = "UNKNOWN"

        return result

    except Exception as error:

        print(
            f"⚠️ Inspection failed: {title} "
            f"(Variant {variant_id}): {error}"
        )

        return None


# =========================================================
# 8. APPEND INVENTORY EVENTS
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
    "url"
]


def record_event(item, timestamp, event,
                 previous_status, new_status):

    os.makedirs(
        DATA_DIR,
        exist_ok=True
    )

    file_exists = os.path.exists(
        EVENTS_CSV
    )

    with open(
        EVENTS_CSV,
        "a",
        newline="",
        encoding="utf-8"
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=EVENT_HEADERS
        )

        if not file_exists:

            writer.writeheader()

        writer.writerow({

            "timestamp": timestamp,

            "variant_id": item.get(
                "variant_id", ""
            ),

            "product": item.get(
                "title", ""
            ),

            "vendor": item.get(
                "vendor", ""
            ),

            "category": item.get(
                "category", ""
            ),

            "event": event,

            "previous_status": previous_status,

            "new_status": new_status,

            "units": (
                item.get("units")
                if item.get("units") is not None
                else ""
            ),

            "price": f'{item.get("price", 0):.2f}',

            "url": item.get("url", "")

        })


# =========================================================
# 9. UPDATE TIMELINE AND DETECT TRANSITIONS
# =========================================================

BASE_HEADERS = [
    "variant_id",
    "product",
    "category",
    "vendor",
    "current_price",
    "current_units",
    "units_basis",
    "status",
    "previous_status",
    "last_inspected",
    "last_sold_out_at",
    "last_restocked_at",
    "total_sellout_count",
    "total_restock_count",
    "url"
]


def update_timeline(
    previous_state,
    current_results,
    catalog_variant_ids,
    catalog_complete,
    full_ts,
    col_ts
):

    os.makedirs(
        DATA_DIR,
        exist_ok=True
    )

    existing_rows = {}
    existing_headers = []

    # Read existing timeline.
    if os.path.exists(TIMELINE_CSV):

        with open(
            TIMELINE_CSV,
            "r",
            newline="",
            encoding="utf-8"
        ) as file:

            reader = csv.DictReader(file)

            existing_headers = list(
                reader.fieldnames or []
            )

            for row in reader:

                existing_rows[
                    row["variant_id"]
                ] = row

    # Add timestamped columns.
    units_col = f"{col_ts} Units"

    price_col = f"{col_ts} Price ($)"

    historical_cols = [
        header
        for header in existing_headers
        if header not in BASE_HEADERS
    ]

    for column in [units_col, price_col]:

        if column not in historical_cols:

            historical_cols.append(column)

    final_headers = (
        BASE_HEADERS + historical_cols
    )

    current_dict = {
        item["variant_id"]: item
        for item in current_results
    }

    updated_state = dict(previous_state)

    all_variant_ids = list(
        dict.fromkeys(
            list(existing_rows.keys())
            + list(current_dict.keys())
        )
    )

    rows_to_write = []

    transitions = {
        "SOLD_OUT": 0,
        "RESTOCKED": 0,
        "RELISTED": 0
    }

    # Process every known product.
    for variant_id in all_variant_ids:

        row = existing_rows.get(
            variant_id, {}
        ).copy()

        old = previous_state.get(
            variant_id, {}
        )

        # -------------------------------------------------
        # CURRENTLY INSPECTED PRODUCT
        # -------------------------------------------------

        if variant_id in current_dict:

            item = current_dict[variant_id]

            new_status = item["status"]

            previous_status = old.get(
                "status",
                row.get("status", "UNKNOWN")
            )

            last_sold_out = old.get(
                "last_sold_out_at",
                row.get("last_sold_out_at", "")
            )

            last_restocked = old.get(
                "last_restocked_at",
                row.get("last_restocked_at", "")
            )

            sellout_count = int(
                old.get(
                    "total_sellout_count",
                    row.get("total_sellout_count", 0) or 0
                )
            )

            restock_count = int(
                old.get(
                    "total_restock_count",
                    row.get("total_restock_count", 0) or 0
                )
            )

            # Only record confirmed status transitions.
            if (
                previous_status == "IN_STOCK"
                and new_status == "SOLD_OUT"
            ):

                record_event(
                    item,
                    full_ts,
                    "SOLD_OUT",
                    previous_status,
                    new_status
                )

                last_sold_out = full_ts

                sellout_count += 1

                transitions["SOLD_OUT"] += 1

                print(
                    f"🔴 SOLD OUT: {item['title']} "
                    f"({item['vendor']})"
                )

            elif (
                previous_status == "SOLD_OUT"
                and new_status == "IN_STOCK"
            ):

                record_event(
                    item,
                    full_ts,
                    "RESTOCKED",
                    previous_status,
                    new_status
                )

                last_restocked = full_ts

                restock_count += 1

                transitions["RESTOCKED"] += 1

                print(
                    f"🟢 RESTOCKED: {item['title']} "
                    f"({item['vendor']})"
                )

            elif (
                previous_status == "DELISTED"
                and new_status in ["IN_STOCK", "SOLD_OUT"]
            ):

                record_event(
                    item,
                    full_ts,
                    "RELISTED",
                    previous_status,
                    new_status
                )

                transitions["RELISTED"] += 1

                print(
                    f"🔵 RELISTED: {item['title']}"
                )

            # UNKNOWN inspections do not erase a known
            # availability status.
            if new_status == "UNKNOWN":

                effective_status = previous_status

            else:

                effective_status = new_status

            row.update({

                "variant_id": variant_id,

                "product": item["title"],

                "category": item["category"],

                "vendor": item["vendor"],

                "current_price": f'{item["price"]:.2f}',

                "current_units": (
                    str(item["units"])
                    if item["units"] is not None
                    else ""
                ),

                "units_basis": item["units_basis"],

                "status": effective_status,

                "previous_status": previous_status,

                "last_inspected": full_ts,

                "last_sold_out_at": last_sold_out,

                "last_restocked_at": last_restocked,

                "total_sellout_count": sellout_count,

                "total_restock_count": restock_count,

                "url": item["url"]

            })

            # Historical snapshot.
            row[units_col] = (
                str(item["units"])
                if item["units"] is not None
                else "-"
            )

            row[price_col] = f'{item["price"]:.2f}'

            updated_state[variant_id] = {

                **item,

                "status": effective_status,

                "last_inspected": full_ts,

                "last_sold_out_at": last_sold_out,

                "last_restocked_at": last_restocked,

                "total_sellout_count": sellout_count,

                "total_restock_count": restock_count

            }

        # -------------------------------------------------
        # PRODUCT NO LONGER IN CATALOG
        # -------------------------------------------------

        elif (
            catalog_complete
            and variant_id not in catalog_variant_ids
        ):

            previous_status = old.get(
                "status",
                row.get("status", "UNKNOWN")
            )

            if previous_status != "DELISTED":

                delisted_item = {

                    "variant_id": variant_id,

                    "title": row.get("product", ""),

                    "vendor": row.get("vendor", ""),

                    "category": row.get("category", ""),

                    "price": float(
                        row.get("current_price") or 0
                    ),

                    "units": 0,

                    "url": row.get("url", "")

                }

                record_event(
                    delisted_item,
                    full_ts,
                    "DELISTED",
                    previous_status,
                    "DELISTED"
                )

                print(
                    f"⚪ DELISTED: "
                    f"{row.get('product', variant_id)}"
                )

            row["status"] = "DELISTED"

            row["previous_status"] = previous_status

            row["current_units"] = "0"

            row[units_col] = "0"

            row[price_col] = "-"

            updated_state[variant_id] = {

                **old,

                "status": "DELISTED",

                "last_inspected": full_ts

            }

        # -------------------------------------------------
        # PAGE INSPECTION FAILED OR CATALOG INCOMPLETE
        # -------------------------------------------------

        else:

            # Preserve previous information. Do not invent
            # a sellout or delisting event.
            row.setdefault(
                "variant_id",
                variant_id
            )

        rows_to_write.append(row)

    # Sort by category and available order ceiling.
    def sort_key(row):

        try:

            units = int(
                row.get("current_units") or 0
            )

        except (ValueError, TypeError):

            units = 0

        return (
            row.get("category", ""),
            -units,
            row.get("product", "")
        )

    rows_to_write.sort(
        key=sort_key
    )

    # Save timeline.
    with open(
        TIMELINE_CSV,
        "w",
        newline="",
        encoding="utf-8"
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=final_headers,
            extrasaction="ignore"
        )

        writer.writeheader()

        writer.writerows(rows_to_write)

    save_state(updated_state)

    return transitions, len(rows_to_write)


# =========================================================
# 10. MAIN INVENTORY AUDIT
# =========================================================

def probe_fresh_produce():

    full_ts, col_ts = get_hst_timestamps()

    print("\n" + "=" * 100)

    print(
        " FARM LINK HAWAIʻI: FRESH PRODUCE "
        "INVENTORY & RESTOCK AUDIT"
    )

    print(
        f" Audit Timestamp: {full_ts}"
    )

    print("=" * 100 + "\n")

    previous_state = load_state()

    products, catalog_complete = (
        fetch_all_fresh_produce()
    )

    if not products:

        print(
            "❌ No fresh produce products located."
        )

        return

    catalog_variant_ids = set()

    for product in products:

        for variant in product.get("variants", []):

            variant_id = str(
                variant.get("id", "")
            )

            if variant_id:

                catalog_variant_ids.add(
                    variant_id
                )

    print(
        f"\n📦 Discovered "
        f"{len(catalog_variant_ids)} unique variants.\n"
    )

    print(
        f"{'PRODUCT':<38} | "
        f"{'CATEGORY':<13} | "
        f"{'PRICE':<9} | "
        f"{'VENDOR':<20} | "
        f"{'STATUS / CEILING'}"
    )

    print("-" * 110)

    inspected_results = []

    in_stock_count = 0
    sold_out_count = 0
    unknown_count = 0
    failed_count = 0

    for product in products:

        category = product[
            "_tracked_category"
        ]

        for variant in product.get(
            "variants", []
        ):

            result = inspect_product_variant(
                product,
                variant,
                category
            )

            if result is None:

                failed_count += 1

                continue

            inspected_results.append(
                result
            )

            if result["status"] == "IN_STOCK":

                in_stock_count += 1

            elif result["status"] == "SOLD_OUT":

                sold_out_count += 1

            else:

                unknown_count += 1

            if result["units"] is not None:

                stock_text = (
                    f'{result["units"]} units'
                )

            elif result["status"] == "IN_STOCK":

                stock_text = (
                    "Available; ceiling undisclosed"
                )

            else:

                stock_text = "Unknown"

            print(
                f'{result["title"][:36]:<38} | '
                f'{category:<13} | '
                f'${result["price"]:<8.2f} | '
                f'{result["vendor"][:18]:<20} | '
                f'{result["status"]}: {stock_text}'
            )

            time.sleep(PRODUCT_DELAY)

    # Update historical records and detect transitions.
    transitions, total_records = update_timeline(
        previous_state,
        inspected_results,
        catalog_variant_ids,
        catalog_complete,
        full_ts,
        col_ts
    )

    print("\n" + "=" * 100)

    print(" INVENTORY AUDIT SUMMARY")

    print("-" * 100)

    print(
        f" 🟢 Available for order: {in_stock_count}"
    )

    print(
        f" 🔴 Sold out:            {sold_out_count}"
    )

    print(
        f" ⚪ Unknown status:       {unknown_count}"
    )

    print(
        f" ⚠️ Inspection failures:   {failed_count}"
    )

    print("-" * 100)

    print(" INVENTORY TRANSITIONS THIS RUN")

    print(
        f" 🔴 Newly sold out:       {transitions['SOLD_OUT']}"
    )

    print(
        f" 🟢 Recently restocked:   {transitions['RESTOCKED']}"
    )

    print(
        f" 🔵 Relisted:             {transitions['RELISTED']}"
    )

    print("-" * 100)

    print(
        f" 📊 Total historical SKUs: {total_records}"
    )

    print(
        f" 📁 Timeline: {TIMELINE_CSV}"
    )

    print(
        f" 📁 Events:   {EVENTS_CSV}"
    )

    print(
        f" 📁 State:    {STATE_FILE}"
    )

    print("=" * 100 + "\n")


# =========================================================
# 11. EXECUTION
# =========================================================

if __name__ == "__main__":

    probe_fresh_produce()
