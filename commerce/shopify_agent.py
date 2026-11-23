#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
NEXUS COMMERCE :: autonomous Shopify operations agent
#Hack_The_World

A single-file business partner that runs on Termux/Android with zero pip installs.
It observes the store, thinks, acts within policy, and reports progress back to you.

    python3 shopify_agent.py init      # write config.json
    python3 shopify_agent.py demo      # mock store, no credentials needed
    python3 shopify_agent.py run       # one live cycle
    python3 shopify_agent.py loop      # autonomous daemon
    python3 shopify_agent.py serve     # dashboard only
    python3 shopify_agent.py report    # print latest briefing

Stdlib only. No requests, no pip, no build tools.
"""

import argparse
import base64
import json
import os
import random
import re
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# --------------------------------------------------------------------------
# paths & constants
# --------------------------------------------------------------------------

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
DB_PATH = os.path.join(HERE, "agent.db")
REPORT_DIR = os.path.join(HERE, "reports")
HALT_FILE = os.path.join(HERE, "HALT")
TOKEN_FILE = os.path.join(HERE, ".dashboard_token")


def dashboard_token():
    """Every /api call needs this. Stops other websites (and apps without it) from driving your store."""
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE) as fh:
            tok = fh.read().strip()
        if tok:
            return tok
    import secrets
    tok = secrets.token_urlsafe(18)
    with open(TOKEN_FILE, "w") as fh:
        fh.write(tok)
    os.chmod(TOKEN_FILE, 0o600)
    return tok

SHOPIFY_API_VERSION = "2026-07"
ANTHROPIC_VERSION = "2023-06-01"
UA = "NexusCommerceAgent/1.0"

DEFAULT_CONFIG = {
    "store_domain": "your-store.myshopify.com",
    "shopify_token": "shpat_xxxxxxxxxxxxxxxxxxxxxxxx",
    "anthropic_api_key": "",
    "model": "claude-sonnet-5-5",
    "lookback_days": 30,
    "dashboard_port": 8420,
    "loop_interval_minutes": 180,
    "currency": "USD",
    "goals": [
        "Grow revenue without discounting the brand into the ground",
        "Never let a bestseller go out of stock",
        "Every product page should be worth landing on from search",
    ],
    "policy": {
        "dry_run": True,
        "max_actions_per_cycle": 8,
        "max_price_change_pct": 15.0,
        "max_discount_pct": 25.0,
        "price_floor": 1.00,
        "allow_price_changes": True,
        "allow_inventory_changes": True,
        "allow_content_changes": True,
        "allow_discounts": True,
        "allow_publish_unpublish": True,
        "allow_fulfillment": False,
        "approval_required_over_usd": 100.0,
    },
    "notify_termux": True,
}


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def money(x, cur="USD"):
    sym = {"USD": "$", "EUR": "\u20ac", "GBP": "\u00a3", "CAD": "C$", "AUD": "A$"}.get(cur, "")
    return "%s%s" % (sym, format(round(float(x), 2), ",.2f"))


def log(msg, tag="AGENT"):
    stamp = utcnow().strftime("%H:%M:%S")
    print("[%s] %-8s %s" % (stamp, tag, msg), flush=True)


class AgentError(Exception):
    pass


# --------------------------------------------------------------------------
# config
# --------------------------------------------------------------------------

def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            user = json.load(fh)
        policy = cfg["policy"]
        policy.update(user.pop("policy", {}) or {})
        cfg.update(user)
        cfg["policy"] = policy
    # environment always wins, so secrets can stay out of the file
    for env_key, cfg_key in (
        ("SHOPIFY_STORE", "store_domain"),
        ("SHOPIFY_TOKEN", "shopify_token"),
        ("ANTHROPIC_API_KEY", "anthropic_api_key"),
        ("AGENT_MODEL", "model"),
    ):
        if os.environ.get(env_key):
            cfg[cfg_key] = os.environ[env_key]
    if os.environ.get("AGENT_LIVE") == "1":
        cfg["policy"]["dry_run"] = False
    return cfg


def write_default_config():
    if os.path.exists(CONFIG_PATH):
        log("config.json already exists - leaving it alone", "INIT")
        return
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump(DEFAULT_CONFIG, fh, indent=2)
    log("wrote %s" % CONFIG_PATH, "INIT")


# --------------------------------------------------------------------------
# storage
# --------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    target TEXT,
    target_label TEXT,
    params TEXT NOT NULL,
    reason TEXT,
    impact TEXT,
    status TEXT NOT NULL,
    dry_run INTEGER NOT NULL,
    result TEXT
);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    headline TEXT NOT NULL,
    body TEXT NOT NULL,
    metrics TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path=DB_PATH):
        self.path = path
        self._local = threading.local()
        with self.conn() as c:
            c.executescript(SCHEMA)

    def conn(self):
        if not hasattr(self._local, "c"):
            self._local.c = sqlite3.connect(self.path, timeout=30)
            self._local.c.row_factory = sqlite3.Row
        return self._local.c

    def journal(self, level, message):
        with self.conn() as c:
            c.execute(
                "INSERT INTO journal (ts, level, message) VALUES (?,?,?)",
                (iso(utcnow()), level, message),
            )

    def save_metrics(self, payload):
        with self.conn() as c:
            c.execute(
                "INSERT INTO metrics (ts, payload) VALUES (?,?)",
                (iso(utcnow()), json.dumps(payload)),
            )

    def previous_metrics(self):
        rows = self.conn().execute(
            "SELECT payload FROM metrics ORDER BY id DESC LIMIT 2"
        ).fetchall()
        if len(rows) < 2:
            return None
        return json.loads(rows[1]["payload"])

    def metric_series(self, limit=30):
        rows = self.conn().execute(
            "SELECT ts, payload FROM metrics ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        out = []
        for r in reversed(rows):
            p = json.loads(r["payload"])
            p["_ts"] = r["ts"]
            out.append(p)
        return out

    def record_action(self, action, status, dry_run, result=None):
        with self.conn() as c:
            cur = c.execute(
                """INSERT INTO actions
                   (ts, kind, target, target_label, params, reason, impact, status, dry_run, result)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    iso(utcnow()),
                    action.get("type", "unknown"),
                    action.get("target", ""),
                    action.get("target_label", ""),
                    json.dumps(action.get("params", {})),
                    action.get("reason", ""),
                    action.get("impact", ""),
                    status,
                    1 if dry_run else 0,
                    json.dumps(result) if result is not None else None,
                ),
            )
            return cur.lastrowid

    def update_action(self, action_id, status, result=None):
        with self.conn() as c:
            c.execute(
                "UPDATE actions SET status=?, result=? WHERE id=?",
                (status, json.dumps(result) if result is not None else None, action_id),
            )

    def get_action(self, action_id):
        row = self.conn().execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
        return dict(row) if row else None

    def recent_actions(self, limit=40):
        rows = self.conn().execute(
            "SELECT * FROM actions ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def pending_actions(self):
        rows = self.conn().execute(
            "SELECT * FROM actions WHERE status='awaiting_approval' ORDER BY id DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def save_report(self, headline, body, metrics):
        with self.conn() as c:
            c.execute(
                "INSERT INTO reports (ts, headline, body, metrics) VALUES (?,?,?,?)",
                (iso(utcnow()), headline, body, json.dumps(metrics)),
            )

    def latest_report(self):
        row = self.conn().execute("SELECT * FROM reports ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def recent_journal(self, limit=60):
        rows = self.conn().execute(
            "SELECT * FROM journal ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# http helper (stdlib only)
# --------------------------------------------------------------------------

def http_post_json(url, headers, payload, timeout=60):
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", UA)
    for k, v in headers.items():
        req.add_header(k, v)
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"error": raw}
    except urllib.error.URLError as e:
        raise AgentError("network unreachable: %s" % e.reason)


# --------------------------------------------------------------------------
# shopify client
# --------------------------------------------------------------------------

class ShopifyClient:
    """GraphQL Admin API client with cost-aware throttling."""

    def __init__(self, domain, token, store=None):
        if not domain or "myshopify.com" not in domain:
            raise AgentError("store_domain must look like your-store.myshopify.com")
        if not token or not token.startswith("shpat_"):
            raise AgentError("shopify_token missing - create a custom app and copy its Admin API token")
        self.domain = domain.replace("https://", "").strip("/")
        self.token = token
        self.store = store
        self.endpoint = "https://%s/admin/api/%s/graphql.json" % (self.domain, SHOPIFY_API_VERSION)
        self.available_points = 1000

    def gql(self, query, variables=None, attempt=0):
        # Shopify uses a 1000-point leaky bucket refilling at 50/sec. Breathe when low.
        if self.available_points < 200:
            wait = (250 - self.available_points) / 50.0
            log("throttle guard: sleeping %.1fs" % wait, "SHOPIFY")
            time.sleep(max(wait, 0.5))

        status, data = http_post_json(
            self.endpoint,
            {"X-Shopify-Access-Token": self.token},
            {"query": query, "variables": variables or {}},
        )

        cost = (data.get("extensions") or {}).get("cost") or {}
        throttle = cost.get("throttleStatus") or {}
        if "currentlyAvailable" in throttle:
            self.available_points = throttle["currentlyAvailable"]

        if status == 401 or status == 403:
            raise AgentError("Shopify rejected the token (%s). Check the app's Admin API scopes." % status)
        if status == 429 or _is_throttled(data):
            if attempt >= 3:
                raise AgentError("Shopify throttled the agent repeatedly; back off and retry later")
            time.sleep(2 ** attempt + 1)
            return self.gql(query, variables, attempt + 1)
        if status >= 400:
            raise AgentError("Shopify HTTP %s: %s" % (status, json.dumps(data)[:400]))
        if data.get("errors"):
            raise AgentError("GraphQL error: %s" % json.dumps(data["errors"])[:400])
        return data.get("data") or {}


def _is_throttled(data):
    for err in data.get("errors") or []:
        if (err.get("extensions") or {}).get("code") == "THROTTLED":
            return True
    return False


# --------------------------------------------------------------------------
# graphql documents
# --------------------------------------------------------------------------

Q_SHOP = """
query { shop { name myshopifyDomain currencyCode plan { displayName } } }
"""

Q_ORDERS = """
query Orders($q: String!, $cursor: String) {
  orders(first: 100, query: $q, after: $cursor, sortKey: CREATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id name createdAt
      displayFulfillmentStatus
      displayFinancialStatus
      currentTotalPriceSet { shopMoney { amount currencyCode } }
      customer { id displayName numberOfOrders }
      lineItems(first: 20) {
        nodes { quantity title variant { id price product { id title } } }
      }
    }
  }
}
"""

Q_PRODUCTS = """
query Products($cursor: String) {
  products(first: 100, after: $cursor) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id title handle status totalInventory createdAt
      description
      seo { title description }
      featuredMedia { id }
      variants(first: 25) {
        nodes { id title price inventoryQuantity inventoryItem { id tracked } sku }
      }
    }
  }
}
"""

Q_CUSTOMERS = """
query { customersCount { count } }
"""


# --------------------------------------------------------------------------
# mock store - lets the whole loop run before a real store exists
# --------------------------------------------------------------------------

class MockShopify:
    """Deterministic fake storefront so the agent is testable with zero credentials."""

    PRODUCT_SEED = [
        ("Phosphor Terminal Hoodie", 68.00, 41, True),
        ("Glitchcore Sticker Pack", 12.00, 6, True),
        ("Red Pill Enamel Pin", 9.50, 0, True),
        ("Neural Mesh Beanie", 32.00, 88, True),
        ("Cyberdeck Build Manual (PDF)", 24.00, 999, False),
        ("Signal Jammer Tee", 34.00, 3, True),
        ("Zero Day Mousepad", 22.00, 54, True),
        ("Root Access Mug", 18.00, 27, False),
    ]

    def __init__(self, seed=7):
        self.rng = random.Random(seed)
        self.available_points = 1000

    def shop(self):
        return {"name": "Matrix Market (demo)", "myshopifyDomain": "demo.myshopify.com",
                "currencyCode": "USD", "plan": {"displayName": "Basic"}}

    def products(self):
        out = []
        for i, (title, price, qty, tracked) in enumerate(self.PRODUCT_SEED):
            has_seo = i % 3 != 0
            out.append({
                "id": "gid://shopify/Product/%d" % (1000 + i),
                "title": title,
                "handle": title.lower().replace(" ", "-").replace("(", "").replace(")", ""),
                "status": "DRAFT" if i == 4 else "ACTIVE",
                "totalInventory": qty,
                "description": ("A thing you can buy." if i % 4 == 0 else
                                "Heavyweight, screen printed, built for people who read the source."),
                "seo": {"title": title if has_seo else None,
                        "description": "Buy %s." % title if has_seo else None},
                "variants": {"nodes": [{
                    "id": "gid://shopify/ProductVariant/%d" % (5000 + i),
                    "title": "Default",
                    "price": "%.2f" % price,
                    "inventoryQuantity": qty,
                    "sku": "NX-%03d" % i,
                    "inventoryItem": {"id": "gid://shopify/InventoryItem/%d" % (9000 + i),
                                      "tracked": tracked},
                }]},
            })
        return out

    def orders(self, days):
        prods = self.products()
        out = []
        now = utcnow()
        # a plausible sales curve with a weekend bump
        for d in range(days):
            day = now - timedelta(days=d)
            base = 4 if day.weekday() >= 5 else 2
            count = max(0, int(self.rng.gauss(base, 1.4)))
            for n in range(count):
                p = self.rng.choice(prods)
                v = p["variants"]["nodes"][0]
                qty = self.rng.choice([1, 1, 1, 2, 3])
                total = float(v["price"]) * qty
                unful = self.rng.random() < 0.18 and d < 4
                out.append({
                    "id": "gid://shopify/Order/%d%d" % (d, n),
                    "name": "#%d" % (1500 + len(out)),
                    "createdAt": iso(day),
                    "displayFulfillmentStatus": "UNFULFILLED" if unful else "FULFILLED",
                    "displayFinancialStatus": "PAID",
                    "currentTotalPriceSet": {"shopMoney": {"amount": "%.2f" % total,
                                                           "currencyCode": "USD"}},
                    "customer": {"id": "gid://shopify/Customer/%d" % self.rng.randint(1, 60),
                                 "displayName": "Demo Buyer", "numberOfOrders": str(self.rng.randint(1, 5))},
                    "lineItems": {"nodes": [{"quantity": qty, "title": p["title"],
                                             "variant": {"id": v["id"], "price": v["price"],
                                                         "product": {"id": p["id"], "title": p["title"]}}}]},
                })
        return out

    def customers_count(self):
        return 143


# --------------------------------------------------------------------------
# observation :: turn raw store data into a situation report
# --------------------------------------------------------------------------

Q_LOCATIONS = """
query { locations(first: 5, includeInactive: false) { nodes { id name isActive } } }
"""

M_TAGS_ADD = """
mutation TagsAdd($id: ID!, $tags: [String!]!) {
  tagsAdd(id: $id, tags: $tags) { node { id } userErrors { field message } }
}
"""

M_PRODUCT_UPDATE = """
mutation ProductUpdate($product: ProductUpdateInput!) {
  productUpdate(product: $product) {
    product { id title status seo { title description } }
    userErrors { field message }
  }
}
"""

M_VARIANTS_UPDATE = """
mutation VariantsUpdate($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
  productVariantsBulkUpdate(productId: $productId, variants: $variants) {
    productVariants { id price }
    userErrors { field message }
  }
}
"""

M_INVENTORY_ADJUST = """
mutation InventoryAdjust($input: InventoryAdjustQuantitiesInput!) {
  inventoryAdjustQuantities(input: $input) {
    inventoryAdjustmentGroup { createdAt reason }
    userErrors { field message }
  }
}
"""

M_DISCOUNT_CREATE = """
mutation DiscountCreate($basicCodeDiscount: DiscountCodeBasicInput!) {
  discountCodeBasicCreate(basicCodeDiscount: $basicCodeDiscount) {
    codeDiscountNode { id }
    userErrors { field message }
  }
}
"""


class Observer:
    """Collects store telemetry and derives the numbers a partner would actually care about."""

    def __init__(self, cfg, client=None, mock=None):
        self.cfg = cfg
        self.client = client
        self.mock = mock
        self.days = int(cfg.get("lookback_days", 30))
        self.variant_prices = {}

    # -- raw pulls ---------------------------------------------------------

    def _pull(self):
        if self.mock:
            return self.mock.shop(), self.mock.orders(self.days), self.mock.products(), self.mock.customers_count()
        shop = self.client.gql(Q_SHOP)["shop"]
        since = iso(utcnow() - timedelta(days=self.days))
        orders, cursor = [], None
        while True:
            page = self.client.gql(Q_ORDERS, {"q": "created_at:>=%s" % since, "cursor": cursor})["orders"]
            orders.extend(page["nodes"])
            if not page["pageInfo"]["hasNextPage"] or len(orders) > 2000:
                break
            cursor = page["pageInfo"]["endCursor"]
        products, cursor = [], None
        while True:
            page = self.client.gql(Q_PRODUCTS, {"cursor": cursor})["products"]
            products.extend(page["nodes"])
            if not page["pageInfo"]["hasNextPage"] or len(products) > 1000:
                break
            cursor = page["pageInfo"]["endCursor"]
        try:
            customers = self.client.gql(Q_CUSTOMERS)["customersCount"]["count"]
        except Exception:
            customers = None
        return shop, orders, products, customers

    # -- derivation --------------------------------------------------------

    def snapshot(self):
        shop, orders, products, customers = self._pull()
        cur = shop.get("currencyCode") or self.cfg.get("currency", "USD")
        now = utcnow()
        half = self.days / 2.0

        revenue = units = 0.0
        recent_rev = prior_rev = 0.0
        daily = {}
        product_units = {}
        product_rev = {}
        customer_orders = {}
        unfulfilled = []

        for o in orders:
            amt = float(o["currentTotalPriceSet"]["shopMoney"]["amount"])
            created = datetime.strptime(o["createdAt"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            age = (now - created).total_seconds() / 86400.0
            revenue += amt
            if age <= half:
                recent_rev += amt
            else:
                prior_rev += amt
            key = created.strftime("%Y-%m-%d")
            d = daily.setdefault(key, {"date": key, "revenue": 0.0, "orders": 0})
            d["revenue"] += amt
            d["orders"] += 1
            cid = (o.get("customer") or {}).get("id")
            if cid:
                customer_orders[cid] = customer_orders.get(cid, 0) + 1
            if o.get("displayFulfillmentStatus") == "UNFULFILLED":
                unfulfilled.append({"id": o["id"], "name": o["name"], "age_days": round(age, 1),
                                    "value": round(amt, 2)})
            for li in (o.get("lineItems") or {}).get("nodes", []):
                v = li.get("variant") or {}
                p = (v.get("product") or {})
                pid = p.get("id")
                if not pid:
                    continue
                q = li.get("quantity", 0)
                units += q
                product_units[pid] = product_units.get(pid, 0) + q
                product_rev[pid] = product_rev.get(pid, 0.0) + q * float(v.get("price") or 0)

        orders_count = len(orders)
        aov = revenue / orders_count if orders_count else 0.0
        trend_pct = ((recent_rev - prior_rev) / prior_rev * 100.0) if prior_rev > 0 else None
        repeat_rate = (sum(1 for v in customer_orders.values() if v > 1) / len(customer_orders) * 100.0
                       if customer_orders else 0.0)

        by_id = {p["id"]: p for p in products}
        # every variant's current price, so the executor can enforce the price-change cap on any product
        self.variant_prices = {v["id"]: float(v.get("price") or 0)
                               for p in products for v in (p.get("variants") or {}).get("nodes", [])}
        low_stock, out_of_stock, content_gaps, drafts, dead_stock = [], [], [], [], []

        for p in products:
            sold = product_units.get(p["id"], 0)
            velocity = sold / float(self.days)  # units/day
            if p.get("status") == "DRAFT":
                drafts.append({"id": p["id"], "title": p["title"]})
            seo = p.get("seo") or {}
            issues = []
            if not seo.get("title"):
                issues.append("no SEO title")
            if not seo.get("description"):
                issues.append("no meta description")
            if len((p.get("description") or "").strip()) < 60:
                issues.append("thin description")
            if issues:
                content_gaps.append({"id": p["id"], "title": p["title"], "issues": issues,
                                     "units_sold": sold})
            for v in (p.get("variants") or {}).get("nodes", []):
                qty = v.get("inventoryQuantity")
                tracked = ((v.get("inventoryItem") or {}).get("tracked"))
                if qty is None or not tracked:
                    continue
                entry = {
                    "product_id": p["id"], "title": p["title"], "variant_id": v["id"],
                    "inventory_item_id": (v.get("inventoryItem") or {}).get("id"),
                    "sku": v.get("sku"), "qty": qty, "price": float(v.get("price") or 0),
                    "velocity_per_day": round(velocity, 3),
                    "days_of_cover": round(qty / velocity, 1) if velocity > 0 else None,
                }
                if qty <= 0:
                    out_of_stock.append(entry)
                elif velocity > 0 and qty / velocity <= 14:
                    low_stock.append(entry)
            if sold == 0 and p.get("status") == "ACTIVE":
                dead_stock.append({"id": p["id"], "title": p["title"],
                                   "inventory": p.get("totalInventory")})

        top = sorted(product_rev.items(), key=lambda kv: kv[1], reverse=True)[:8]
        top_products = [{
            "id": pid,
            "title": (by_id.get(pid) or {}).get("title", "unknown"),
            "units": product_units.get(pid, 0),
            "revenue": round(rev, 2),
        } for pid, rev in top]

        low_stock.sort(key=lambda e: (e["days_of_cover"] if e["days_of_cover"] is not None else 999))

        return {
            "generated_at": iso(now),
            "shop_name": shop.get("name"),
            "currency": cur,
            "window_days": self.days,
            "revenue": round(revenue, 2),
            "orders": orders_count,
            "units": int(units),
            "aov": round(aov, 2),
            "trend_pct": round(trend_pct, 1) if trend_pct is not None else None,
            "repeat_rate_pct": round(repeat_rate, 1),
            "customers": customers,
            "active_products": sum(1 for p in products if p.get("status") == "ACTIVE"),
            "daily": [daily[k] for k in sorted(daily)],
            "top_products": top_products,
            "low_stock": low_stock[:12],
            "out_of_stock": out_of_stock[:12],
            "dead_stock": dead_stock[:12],
            "content_gaps": sorted(content_gaps, key=lambda g: -g["units_sold"])[:12],
            "drafts": drafts[:10],
            "unfulfilled": sorted(unfulfilled, key=lambda u: -u["age_days"])[:15],
        }


def diff_metrics(current, previous):
    """What actually moved since the last cycle - this is the 'progress' half of the report."""
    if not previous:
        return {}
    out = {}
    for key in ("revenue", "orders", "aov", "units", "repeat_rate_pct", "active_products"):
        now_v, then_v = current.get(key), previous.get(key)
        if isinstance(now_v, (int, float)) and isinstance(then_v, (int, float)):
            delta = now_v - then_v
            pct = (delta / then_v * 100.0) if then_v else None
            out[key] = {"from": then_v, "to": now_v, "delta": round(delta, 2),
                        "pct": round(pct, 1) if pct is not None else None}
    out["_since"] = previous.get("generated_at")
    return out


# --------------------------------------------------------------------------
# the brain :: Claude decides, or a deterministic fallback does
# --------------------------------------------------------------------------

BRAIN_SYSTEM = """You are the operations brain of an autonomous Shopify agent working for a solo \
founder. You are a business partner, not a cheerleader: name problems plainly, prioritise ruthlessly, \
and never propose busywork.

You receive a JSON situation report and return JSON ONLY - no prose, no markdown fences.

Schema:
{
  "headline": "one sentence, under 90 chars, what matters most right now",
  "assessment": "2-4 sentences of honest read on the state of the business",
  "wins": ["things that improved since last cycle"],
  "risks": ["things that will cost money if ignored, most urgent first"],
  "actions": [
    {
      "type": "tag_order|tag_product|adjust_inventory|update_price|update_seo|update_description|set_product_status|create_discount",
      "target": "the gid the action applies to",
      "target_label": "human readable name",
      "params": { ... },
      "reason": "why this, why now - one sentence",
      "impact": "what you expect to change",
      "confidence": 0.0-1.0
    }
  ],
  "next_focus": "the one thing the founder should personally do that the agent cannot"
}

Action params by type:
- tag_order / tag_product: {"tags": ["..."]}
- adjust_inventory: {"delta": int}  (requires inventory_item_id in target)
- update_price: {"product_id": "gid...", "variant_id": "gid...", "price": "29.99"}
- update_seo: {"seo_title": "<=60 chars", "seo_description": "<=155 chars"}
- update_description: {"description_html": "<p>...</p>"}
- set_product_status: {"status": "ACTIVE"|"DRAFT"}
- create_discount: {"code": "UPPERCASE", "percentage": 10, "days": 14, "usage_limit": 200}

Rules:
- Propose at most the number of actions given in max_actions. Fewer is better if fewer are justified.
- Never propose an action you cannot justify with a number from the report.
- Respect the policy limits given. Do not propose actions whose category is disabled.
- If the store has almost no data, say so honestly and propose setup work, not fake optimisation.
- Write SEO and descriptions in the store's own voice, specific to the product. No filler adjectives.
"""


class Brain:
    def __init__(self, cfg):
        self.cfg = cfg
        self.key = cfg.get("anthropic_api_key") or ""
        self.model = cfg.get("model", "claude-sonnet-5-5")

    @property
    def available(self):
        return bool(self.key)

    def think(self, snapshot, deltas, policy):
        if not self.available:
            log("no Anthropic key - using deterministic fallback brain", "BRAIN")
            return heuristic_brain(snapshot, deltas, policy)
        payload = {
            "situation": snapshot,
            "since_last_cycle": deltas,
            "goals": self.cfg.get("goals", []),
            "policy": policy,
            "max_actions": policy.get("max_actions_per_cycle", 8),
        }
        body = {
            "model": self.model,
            "max_tokens": 4000,
            "system": BRAIN_SYSTEM,
            "messages": [{"role": "user", "content": json.dumps(payload, default=str)}],
        }
        status, data = http_post_json(
            "https://api.anthropic.com/v1/messages",
            {"x-api-key": self.key, "anthropic-version": ANTHROPIC_VERSION},
            body,
            timeout=120,
        )
        if status >= 400:
            log("Claude API %s: %s" % (status, json.dumps(data)[:200]), "BRAIN")
            return heuristic_brain(snapshot, deltas, policy)
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        parsed = parse_json_blob(text)
        if not parsed:
            log("brain returned unparseable output - falling back", "BRAIN")
            return heuristic_brain(snapshot, deltas, policy)
        parsed.setdefault("actions", [])
        parsed["_engine"] = self.model
        return parsed


def parse_json_blob(text):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?", "", text).strip()
    text = re.sub(r"```$", "", text).strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except Exception:
            return None
    return None


def heuristic_brain(snapshot, deltas, policy):
    """Rules-based partner. Runs with zero API keys so the loop is never dead."""
    actions, risks, wins = [], [], []
    cur = snapshot.get("currency", "USD")
    limit = policy.get("max_actions_per_cycle", 8)

    for key, label in (("revenue", "revenue"), ("orders", "orders"), ("aov", "AOV")):
        d = (deltas or {}).get(key)
        if d and d.get("pct") is not None:
            if d["pct"] > 2:
                wins.append("%s up %.1f%% since last cycle" % (label, d["pct"]))
            elif d["pct"] < -5:
                risks.append("%s down %.1f%% since last cycle" % (label, d["pct"]))

    for item in snapshot.get("out_of_stock", [])[:3]:
        risks.append("%s is out of stock and still selling" % item["title"])
    for item in snapshot.get("low_stock", [])[:4]:
        cover = item.get("days_of_cover")
        if cover is not None and cover <= 10:
            risks.append("%s has ~%.0f days of stock left" % (item["title"], cover))

    stale = [u for u in snapshot.get("unfulfilled", []) if u["age_days"] >= 2]
    if stale:
        risks.append("%d order(s) unfulfilled for 2+ days" % len(stale))
        for o in stale[:2]:
            actions.append({
                "type": "tag_order", "target": o["id"], "target_label": o["name"],
                "params": {"tags": ["needs-fulfillment", "agent-flagged"]},
                "reason": "Order %s has been sitting unfulfilled for %.1f days." % (o["name"], o["age_days"]),
                "impact": "Surfaces the backlog in your admin so it stops aging.",
                "confidence": 0.9,
            })

    if policy.get("allow_content_changes", True):
        for gap in snapshot.get("content_gaps", [])[:3]:
            if "no SEO title" in gap["issues"] or "no meta description" in gap["issues"]:
                actions.append({
                    "type": "update_seo", "target": gap["id"], "target_label": gap["title"],
                    "params": {
                        "seo_title": gap["title"][:60],
                        "seo_description": ("%s - in stock now. Free of filler, built to last."
                                            % gap["title"])[:155],
                    },
                    "reason": "This product has %s; the page is invisible to search."
                              % " and ".join(gap["issues"][:2]),
                    "impact": "Product becomes indexable and clickable from search results.",
                    "confidence": 0.6,
                })

    if policy.get("allow_discounts", True) and snapshot.get("dead_stock"):
        dead = snapshot["dead_stock"][0]
        pct = min(15, policy.get("max_discount_pct", 25))
        actions.append({
            "type": "create_discount", "target": "", "target_label": "store-wide",
            "params": {"code": "MOVEIT%d" % int(pct), "percentage": pct, "days": 14, "usage_limit": 200},
            "reason": "%d product(s) sold zero units in %d days, including %s."
                      % (len(snapshot["dead_stock"]), snapshot["window_days"], dead["title"]),
            "impact": "Tests whether price is the blocker before you write the inventory off.",
            "confidence": 0.45,
        })

    if snapshot["orders"] == 0:
        assessment = ("No orders in the last %d days. There is nothing to optimise yet - the bottleneck "
                      "is traffic, not conversion. Every action below is setup work, not tuning."
                      % snapshot["window_days"])
        headline = "No sales yet: the job is getting the first visitor, not tuning the store"
        focus = "Pick one traffic channel and post to it daily for two weeks. The agent cannot make demand."
    else:
        assessment = ("%s in revenue across %d orders (%s AOV) over %d days. Repeat rate %.1f%%. "
                      "%d risk(s) flagged."
                      % (money(snapshot["revenue"], cur), snapshot["orders"], money(snapshot["aov"], cur),
                         snapshot["window_days"], snapshot["repeat_rate_pct"], len(risks)))
        headline = (risks[0] if risks else
                    "Store steady at %s over %d days" % (money(snapshot["revenue"], cur),
                                                         snapshot["window_days"]))
        focus = ("Restock what is about to run out." if snapshot.get("low_stock")
                 else "Find one new traffic source; the store side is handled.")

    return {
        "headline": headline[:90],
        "assessment": assessment,
        "wins": wins or ["Nothing measurable improved this cycle."],
        "risks": risks or ["No urgent risks detected."],
        "actions": actions[:limit],
        "next_focus": focus,
        "_engine": "heuristic",
    }


# --------------------------------------------------------------------------
# executor :: policy is enforced here, not in the prompt
# --------------------------------------------------------------------------

ACTION_SPECS = {
    "tag_order":          {"policy": None, "risk": "low",    "label": "Tag order"},
    "tag_product":        {"policy": None, "risk": "low",    "label": "Tag product"},
    "update_seo":         {"policy": "allow_content_changes", "risk": "low",  "label": "Rewrite SEO"},
    "update_description": {"policy": "allow_content_changes", "risk": "low",  "label": "Rewrite description"},
    "adjust_inventory":   {"policy": "allow_inventory_changes", "risk": "medium", "label": "Adjust inventory"},
    "set_product_status": {"policy": "allow_publish_unpublish", "risk": "medium", "label": "Publish/unpublish"},
    "update_price":       {"policy": "allow_price_changes", "risk": "high", "label": "Change price"},
    "create_discount":    {"policy": "allow_discounts", "risk": "high",  "label": "Create discount"},
}

# Never executed, whatever the brain says. Deletion and money-out are yours alone.
FORBIDDEN = {"delete_product", "delete_variant", "refund_order", "cancel_order",
             "delete_customer", "export_customers", "update_payout", "archive_product"}


class PolicyViolation(Exception):
    pass


class Executor:
    def __init__(self, cfg, client, store, snapshot, prices=None):
        self.cfg = cfg
        self.prices = prices or {}
        self.policy = cfg["policy"]
        self.client = client
        self.store = store
        self.snapshot = snapshot
        self._location_id = None

    # -- guards ------------------------------------------------------------

    def halted(self):
        return os.path.exists(HALT_FILE)

    def location_id(self):
        if self._location_id:
            return self._location_id
        if self.client is None:
            self._location_id = "gid://shopify/Location/1"
            return self._location_id
        nodes = self.client.gql(Q_LOCATIONS)["locations"]["nodes"]
        if not nodes:
            raise PolicyViolation("no active location found for inventory changes")
        self._location_id = nodes[0]["id"]
        return self._location_id

    def validate(self, action):
        kind = action.get("type")
        if kind in FORBIDDEN:
            raise PolicyViolation("%s is permanently blocked" % kind)
        spec = ACTION_SPECS.get(kind)
        if not spec:
            raise PolicyViolation("unknown action type '%s'" % kind)
        if spec["policy"] and not self.policy.get(spec["policy"], False):
            raise PolicyViolation("policy '%s' is switched off" % spec["policy"])

        params = action.get("params") or {}

        if kind == "update_price":
            new_price = float(params.get("price", 0))
            floor = float(self.policy.get("price_floor", 1.0))
            if new_price < floor:
                raise PolicyViolation("price %s is below your floor of %s" % (new_price, floor))
            old = self._current_price(params.get("variant_id"))
            if not old:
                raise PolicyViolation("current price of that variant is unknown - run a fresh cycle first")
            if old:
                change = abs(new_price - old) / old * 100.0
                cap = float(self.policy.get("max_price_change_pct", 15))
                if change > cap:
                    raise PolicyViolation("price move of %.1f%% exceeds your %.0f%% cap" % (change, cap))

        if kind == "create_discount":
            pct = float(params.get("percentage", 0))
            cap = float(self.policy.get("max_discount_pct", 25))
            if pct <= 0 or pct > cap:
                raise PolicyViolation("discount of %.0f%% exceeds your %.0f%% cap" % (pct, cap))

        if kind == "adjust_inventory":
            if int(params.get("delta", 0)) == 0:
                raise PolicyViolation("inventory delta of zero does nothing")

        if kind == "set_product_status" and params.get("status") not in ("ACTIVE", "DRAFT"):
            raise PolicyViolation("status must be ACTIVE or DRAFT")

        return spec

    def _current_price(self, variant_id):
        if variant_id in self.prices:
            return self.prices[variant_id]
        for bucket in ("low_stock", "out_of_stock"):
            for e in self.snapshot.get(bucket, []):
                if e.get("variant_id") == variant_id:
                    return e.get("price")
        return None

    def needs_approval(self, action, spec):
        threshold = float(self.policy.get("approval_required_over_usd", 100))
        if spec["risk"] == "high":
            return True
        if action.get("type") == "adjust_inventory":
            est = abs(int((action.get("params") or {}).get("delta", 0))) * 20.0
            return est > threshold
        return False

    # -- run ---------------------------------------------------------------

    def execute(self, action, force=False):
        """Returns (status, result). Status is one of executed / simulated / awaiting_approval / blocked."""
        try:
            spec = self.validate(action)
        except PolicyViolation as e:
            return "blocked", {"reason": str(e)}

        if self.halted():
            return "blocked", {"reason": "HALT file present - all writes are frozen"}

        if self.policy.get("dry_run", True) and not force:
            return "simulated", {"note": "dry run - no write sent", "would_call": action.get("type")}

        if self.needs_approval(action, spec) and not force:
            return "awaiting_approval", {"note": "high-risk action held for your approval"}

        try:
            result = self._dispatch(action)
        except PolicyViolation as e:
            return "blocked", {"reason": str(e)}
        except AgentError as e:
            return "failed", {"reason": str(e)}
        except Exception as e:  # a bad action must never kill the daemon
            return "failed", {"reason": "%s: %s" % (type(e).__name__, e)}

        errors = _user_errors(result)
        if errors:
            return "failed", {"reason": "; ".join(errors), "raw": result}
        return "executed", result

    def _dispatch(self, action):
        kind = action["type"]
        p = action.get("params") or {}
        target = action.get("target") or ""
        c = self.client

        if kind in ("tag_order", "tag_product"):
            return c.gql(M_TAGS_ADD, {"id": target, "tags": p.get("tags", [])})

        if kind == "update_seo":
            return c.gql(M_PRODUCT_UPDATE, {"product": {
                "id": target,
                "seo": {"title": (p.get("seo_title") or "")[:60],
                        "description": (p.get("seo_description") or "")[:155]},
            }})

        if kind == "update_description":
            return c.gql(M_PRODUCT_UPDATE, {"product": {
                "id": target, "descriptionHtml": p.get("description_html", "")}})

        if kind == "set_product_status":
            return c.gql(M_PRODUCT_UPDATE, {"product": {"id": target, "status": p["status"]}})

        if kind == "update_price":
            return c.gql(M_VARIANTS_UPDATE, {
                "productId": p["product_id"],
                "variants": [{"id": p["variant_id"], "price": str(p["price"])}],
            })

        if kind == "adjust_inventory":
            return c.gql(M_INVENTORY_ADJUST, {"input": {
                "reason": "correction",
                "name": "available",
                "changes": [{"delta": int(p["delta"]),
                             "inventoryItemId": target,
                             "locationId": self.location_id()}],
            }})

        if kind == "create_discount":
            starts = utcnow()
            ends = starts + timedelta(days=int(p.get("days", 14)))
            disc = {
                "title": "Agent: %s" % p["code"],
                "code": p["code"].upper(),
                "startsAt": iso(starts),
                "endsAt": iso(ends),
                "customerSelection": {"all": True},
                "customerGets": {
                    "value": {"percentage": float(p["percentage"]) / 100.0},
                    "items": {"all": True},
                },
                "appliesOncePerCustomer": True,
            }
            if p.get("usage_limit"):
                disc["usageLimit"] = int(p["usage_limit"])
            return c.gql(M_DISCOUNT_CREATE, {"basicCodeDiscount": disc})

        raise PolicyViolation("no handler for %s" % kind)


def _user_errors(result):
    errs = []
    for v in (result or {}).values():
        if isinstance(v, dict):
            for e in v.get("userErrors") or []:
                errs.append(e.get("message", "unknown error"))
    return errs


# --------------------------------------------------------------------------
# reporting
# --------------------------------------------------------------------------

STATUS_GLYPH = {"executed": "[DONE]", "simulated": "[DRY ]", "awaiting_approval": "[HOLD]",
                "blocked": "[STOP]", "failed": "[FAIL]"}


def build_report(cfg, snapshot, deltas, thought, outcomes):
    cur = snapshot.get("currency", "USD")
    L = []
    L.append("# %s" % thought.get("headline", "Cycle complete"))
    L.append("")
    L.append("`%s` | %s | window: %d days | brain: %s"
             % (snapshot["generated_at"], snapshot.get("shop_name", "store"),
                snapshot["window_days"], thought.get("_engine", "?")))
    if cfg["policy"].get("dry_run", True):
        L.append("")
        L.append("> **DRY RUN** - nothing was written to the store. Set `dry_run: false` to go live.")
    L.append("")
    L.append("## Where the numbers are")
    L.append("")
    L.append("| Metric | Now | Since last cycle |")
    L.append("|---|---|---|")

    def row(label, key, fmt=None):
        val = snapshot.get(key)
        shown = fmt(val) if fmt else val
        d = (deltas or {}).get(key)
        if d and d.get("pct") is not None:
            arrow = "+" if d["delta"] >= 0 else ""
            change = "%s%s (%s%.1f%%)" % (arrow, round(d["delta"], 2), arrow, d["pct"])
        else:
            change = "-"
        L.append("| %s | %s | %s |" % (label, shown, change))

    row("Revenue", "revenue", lambda v: money(v, cur))
    row("Orders", "orders")
    row("AOV", "aov", lambda v: money(v, cur))
    row("Units", "units")
    row("Repeat rate", "repeat_rate_pct", lambda v: "%s%%" % v)
    if snapshot.get("trend_pct") is not None:
        L.append("| Trend (2nd half vs 1st) | %s%.1f%% | - |"
                 % ("+" if snapshot["trend_pct"] >= 0 else "", snapshot["trend_pct"]))

    L.append("")
    L.append("## Read")
    L.append("")
    L.append(thought.get("assessment", ""))

    if thought.get("wins"):
        L.append("")
        L.append("**Working:**")
        for w in thought["wins"]:
            L.append("- %s" % w)
    if thought.get("risks"):
        L.append("")
        L.append("**Costing you money if ignored:**")
        for r in thought["risks"]:
            L.append("- %s" % r)

    L.append("")
    L.append("## What the agent did")
    L.append("")
    if not outcomes:
        L.append("Nothing needed doing this cycle. That is a valid result.")
    for o in outcomes:
        a, status, res = o["action"], o["status"], o["result"]
        L.append("- `%s` **%s** - %s" % (STATUS_GLYPH.get(status, status.upper()),
                                          ACTION_SPECS.get(a["type"], {}).get("label", a["type"]),
                                          a.get("target_label") or a.get("target", "")))
        L.append("  - why: %s" % a.get("reason", "-"))
        if status in ("blocked", "failed"):
            L.append("  - **%s:** %s" % (status, (res or {}).get("reason", "?")))
        elif status == "awaiting_approval":
            L.append("  - waiting on you: approve in the dashboard or run `approve %s`" % o.get("id"))
        elif a.get("impact"):
            L.append("  - expected: %s" % a["impact"])

    stock = snapshot.get("low_stock", []) + snapshot.get("out_of_stock", [])
    if stock:
        L.append("")
        L.append("## Stock clock")
        L.append("")
        for e in stock[:8]:
            cover = e.get("days_of_cover")
            when = "OUT OF STOCK" if e["qty"] <= 0 else ("~%.0f days left" % cover if cover else "no velocity")
            L.append("- **%s** - %d on hand, %s" % (e["title"], e["qty"], when))

    L.append("")
    L.append("## Your move")
    L.append("")
    L.append(thought.get("next_focus", "-"))
    return "\n".join(L)


def notify_termux(headline):
    try:
        subprocess.run(
            ["termux-notification", "--title", "NEXUS COMMERCE", "--content", headline[:180],
             "--id", "nexus-commerce"],
            check=False, capture_output=True, timeout=10,
        )
    except Exception:
        pass


# --------------------------------------------------------------------------
# the agent
# --------------------------------------------------------------------------

class Agent:
    def __init__(self, cfg, demo=False):
        self.cfg = cfg
        self.demo = demo
        self.store = Store()
        self.mock = MockShopify() if demo else None
        self.client = None
        if not demo:
            self.client = ShopifyClient(cfg["store_domain"], cfg["shopify_token"], self.store)
        self.brain = Brain(cfg)
        self.busy = threading.Lock()
        self.last_snapshot = None
        self.last_prices = {}

    def cycle(self):
        if not self.busy.acquire(blocking=False):
            return {"error": "a cycle is already running"}
        try:
            return self._cycle()
        finally:
            self.busy.release()

    def _cycle(self):
        t0 = time.time()
        self.store.journal("info", "cycle started")
        log("observing store...", "CYCLE")
        obs = Observer(self.cfg, self.client, self.mock)
        snapshot = obs.snapshot()
        self.last_prices = obs.variant_prices
        previous = self.store.previous_metrics()
        self.store.save_metrics(snapshot)
        deltas = diff_metrics(snapshot, previous)
        self.last_snapshot = snapshot
        log("%d orders / %s revenue / %d products flagged"
            % (snapshot["orders"], money(snapshot["revenue"], snapshot["currency"]),
               len(snapshot["low_stock"]) + len(snapshot["content_gaps"])), "CYCLE")

        log("thinking...", "CYCLE")
        thought = self.brain.think(snapshot, deltas, self.cfg["policy"])

        execu = Executor(self.cfg, self.client, self.store, snapshot, self.last_prices)
        outcomes = []
        cap = int(self.cfg["policy"].get("max_actions_per_cycle", 8))
        for action in (thought.get("actions") or [])[:cap]:
            status, result = execu.execute(action)
            aid = self.store.record_action(action, status, self.cfg["policy"].get("dry_run", True), result)
            outcomes.append({"id": aid, "action": action, "status": status, "result": result})
            log("%s %s -> %s" % (STATUS_GLYPH.get(status, status), action.get("type"), status), "ACT")

        body = build_report(self.cfg, snapshot, deltas, thought, outcomes)
        headline = thought.get("headline", "Cycle complete")
        self.store.save_report(headline, body, snapshot)
        os.makedirs(REPORT_DIR, exist_ok=True)
        path = os.path.join(REPORT_DIR, utcnow().strftime("%Y-%m-%d_%H%M") + ".md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)

        self.store.journal("info", "cycle finished in %.1fs - %d action(s)" % (time.time() - t0, len(outcomes)))
        if self.cfg.get("notify_termux"):
            notify_termux(headline)
        log("report saved -> %s" % path, "CYCLE")
        return {"headline": headline, "report": body, "snapshot": snapshot,
                "deltas": deltas, "outcomes": outcomes, "path": path}

    def approve(self, action_id):
        row = self.store.get_action(action_id)
        if not row:
            return {"error": "no action %s" % action_id}
        if row["status"] != "awaiting_approval":
            return {"error": "action %s is '%s', not awaiting approval" % (action_id, row["status"])}
        action = {"type": row["kind"], "target": row["target"], "target_label": row["target_label"],
                  "params": json.loads(row["params"]), "reason": row["reason"]}
        execu = Executor(self.cfg, self.client, self.store, self.last_snapshot or {}, self.last_prices)
        status, result = execu.execute(action, force=True)
        self.store.update_action(action_id, status, result)
        self.store.journal("info", "action %s approved -> %s" % (action_id, status))
        return {"id": action_id, "status": status, "result": result}

    def reject(self, action_id):
        self.store.update_action(action_id, "rejected", {"note": "rejected by owner"})
        self.store.journal("info", "action %s rejected" % action_id)
        return {"id": action_id, "status": "rejected"}

    def state(self):
        report = self.store.latest_report()
        series = self.store.metric_series(30)
        snap = self.last_snapshot or (json.loads(report["metrics"]) if report else None)
        deltas = diff_metrics(snap, self.store.previous_metrics()) if snap else {}
        return {
            "mode": "demo" if self.demo else "live",
            "dry_run": bool(self.cfg["policy"].get("dry_run", True)),
            "halted": os.path.exists(HALT_FILE),
            "brain": self.cfg.get("model") if self.brain.available else "heuristic (no API key)",
            "shop": (snap or {}).get("shop_name") or self.cfg.get("store_domain"),
            "snapshot": snap,
            "deltas": deltas,
            "report": report,
            "history": [{"ts": s.get("_ts"), "revenue": s.get("revenue"), "orders": s.get("orders")}
                        for s in series],
            "actions": self.store.recent_actions(40),
            "pending": self.store.pending_actions(),
            "journal": self.store.recent_journal(40),
            "policy": self.cfg["policy"],
        }


# --------------------------------------------------------------------------
# dashboard server
# --------------------------------------------------------------------------

def make_handler(agent):
    token = dashboard_token()
    page = DASHBOARD_HTML.replace("__NEXUS_TOKEN__", token)

    class Handler(BaseHTTPRequestHandler):
        server_version = UA

        def _authed(self):
            import hmac
            return hmac.compare_digest(self.headers.get("X-Nexus-Token", ""), token)

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            raw = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                return self._send(200, page, "text/html")
            if not self._authed():
                return self._send(401, json.dumps({"error": "missing or wrong token"}))
            if self.path == "/api/state":
                return self._send(200, json.dumps(agent.state(), default=str))
            if self.path.startswith("/api/report"):
                rep = agent.store.latest_report()
                return self._send(200, json.dumps(rep or {}, default=str))
            return self._send(404, json.dumps({"error": "not found"}))

        def do_POST(self):
            if not self._authed():
                return self._send(401, json.dumps({"error": "missing or wrong token"}))
            length = int(self.headers.get("Content-Length") or 0)
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                payload = {}

            if self.path == "/api/run":
                result = {"started": True}
                threading.Thread(target=agent.cycle, daemon=True).start()
                return self._send(202, json.dumps(result))
            if self.path == "/api/approve":
                return self._send(200, json.dumps(agent.approve(int(payload.get("id", 0))), default=str))
            if self.path == "/api/reject":
                return self._send(200, json.dumps(agent.reject(int(payload.get("id", 0))), default=str))
            if self.path == "/api/halt":
                if payload.get("on"):
                    with open(HALT_FILE, "w") as fh:
                        fh.write(iso(utcnow()))
                elif os.path.exists(HALT_FILE):
                    os.remove(HALT_FILE)
                return self._send(200, json.dumps({"halted": os.path.exists(HALT_FILE)}))
            if self.path == "/api/dryrun":
                agent.cfg["policy"]["dry_run"] = bool(payload.get("on"))
                return self._send(200, json.dumps({"dry_run": agent.cfg["policy"]["dry_run"]}))
            return self._send(404, json.dumps({"error": "not found"}))

    return Handler


def serve(agent, host="127.0.0.1", port=8420):
    httpd = ThreadingHTTPServer((host, port), make_handler(agent))
    log("dashboard live -> http://%s:%d" % (host, port), "SERVE")
    if host != "127.0.0.1":
        log("bound beyond localhost - anyone on this network can drive your store", "WARN")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("shutting down", "SERVE")
        httpd.shutdown()


# --------------------------------------------------------------------------
# dashboard markup
# --------------------------------------------------------------------------

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark">
<title>NEXUS COMMERCE</title>
<style>
  :root{
    --void:#05080a; --panel:#0a1114; --panel-2:#0d181c; --rule:#142a20;
    --phos:#4dff9f; --phos-dim:#1e7a51; --ink:#7d9c8c; --ink-bright:#c9e8da;
    --amber:#ffb347; --alert:#ff4d5e; --data:#62d8ff;
    --mono: ui-monospace,"JetBrains Mono","Fira Code","DejaVu Sans Mono",Menlo,monospace;
  }
  *{box-sizing:border-box}
  html,body{margin:0;padding:0;background:var(--void);color:var(--ink-bright);font-family:var(--mono)}
  body{font-size:14px;line-height:1.55;padding:0 0 64px;
       background-image:repeating-linear-gradient(180deg,rgba(77,255,159,.022) 0 1px,transparent 1px 3px);}
  @media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
  .wrap{max-width:780px;margin:0 auto;padding:0 14px}
  .eyebrow{font-size:10px;letter-spacing:.28em;text-transform:uppercase;color:var(--phos-dim)}

  /* --- autonomy bar : the signature element --- */
  header{position:sticky;top:0;z-index:20;background:linear-gradient(180deg,#05080a 70%,rgba(5,8,10,.85));
         border-bottom:1px solid var(--rule);padding:12px 0 10px}
  .brand{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
  .brand h1{margin:0;font-size:15px;letter-spacing:.22em;text-transform:uppercase;color:var(--phos);font-weight:600}
  .brand small{color:var(--phos-dim);font-size:10px;letter-spacing:.2em}
  .switchboard{display:flex;gap:6px;margin-top:10px;flex-wrap:wrap}
  .sw{flex:1 1 auto;min-width:96px;border:1px solid var(--rule);background:var(--panel);
      padding:7px 9px;border-radius:2px;cursor:pointer;text-align:left;color:var(--ink);
      font-family:var(--mono);font-size:11px;letter-spacing:.06em;transition:border-color .15s,color .15s}
  .sw:hover,.sw:focus-visible{border-color:var(--phos-dim);color:var(--ink-bright)}
  .sw:focus-visible{outline:2px solid var(--phos);outline-offset:2px}
  .sw b{display:block;font-size:12px;letter-spacing:.12em;margin-top:2px}
  .sw[data-on="live"] b{color:var(--alert)} .sw[data-on="safe"] b{color:var(--phos)}
  .sw[data-on="warn"] b{color:var(--amber)}
  .pulse{display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--phos);
         margin-right:6px;vertical-align:middle;animation:blip 2.4s ease-in-out infinite}
  @keyframes blip{0%,100%{opacity:.25}50%{opacity:1}}

  section{margin:22px 0}
  h2{font-size:11px;letter-spacing:.26em;text-transform:uppercase;color:var(--phos-dim);
     margin:0 0 10px;padding-bottom:6px;border-bottom:1px solid var(--rule)}

  /* --- metrics --- */
  .grid{display:grid;grid-template-columns:repeat(2,1fr);gap:8px}
  @media(min-width:560px){.grid{grid-template-columns:repeat(4,1fr)}}
  .kpi{background:var(--panel);border:1px solid var(--rule);padding:10px;border-radius:2px}
  .kpi .v{font-size:20px;color:var(--phos);font-variant-numeric:tabular-nums;letter-spacing:-.01em}
  .kpi .d{font-size:11px;font-variant-numeric:tabular-nums}
  .up{color:var(--phos)} .down{color:var(--alert)} .flat{color:var(--ink)}

  .spark{width:100%;height:56px;display:block;margin-top:10px}

  /* --- ledger : agent actions as a spine --- */
  .ledger{border-left:1px solid var(--rule);margin-left:5px;padding-left:0}
  .row{position:relative;padding:9px 0 9px 20px}
  .row::before{content:"";position:absolute;left:-4px;top:16px;width:7px;height:7px;
               border-radius:50%;background:var(--rule);border:1px solid var(--void)}
  .row[data-s="executed"]::before{background:var(--phos)}
  .row[data-s="simulated"]::before{background:var(--data)}
  .row[data-s="awaiting_approval"]::before{background:var(--amber)}
  .row[data-s="blocked"]::before,.row[data-s="failed"]::before{background:var(--alert)}
  .row .t{font-size:13px;color:var(--ink-bright)}
  .row .m{font-size:11.5px;color:var(--ink)}
  .tag{font-size:9.5px;letter-spacing:.16em;text-transform:uppercase;border:1px solid var(--rule);
       padding:1px 5px;border-radius:2px;color:var(--ink)}
  .approve{display:flex;gap:6px;margin-top:6px}
  .approve button{font-family:var(--mono);font-size:11px;letter-spacing:.1em;padding:5px 11px;
        border-radius:2px;cursor:pointer;background:transparent;border:1px solid var(--phos-dim);color:var(--phos)}
  .approve button.no{border-color:#4a2229;color:var(--alert)}
  .approve button:focus-visible{outline:2px solid var(--phos);outline-offset:2px}

  /* --- report --- */
  .report{background:var(--panel);border:1px solid var(--rule);padding:14px;border-radius:2px;
          white-space:pre-wrap;font-size:12.5px;color:var(--ink-bright);overflow-x:auto}
  .empty{border:1px dashed var(--rule);padding:18px;border-radius:2px;color:var(--ink);font-size:12.5px}
  .empty b{color:var(--phos);display:block;margin-bottom:4px;letter-spacing:.1em}
  .jrn{font-size:11px;color:var(--ink)}
  .jrn div{padding:2px 0;border-bottom:1px dotted #101d18}
  footer{color:var(--phos-dim);font-size:10px;letter-spacing:.2em;text-align:center;margin-top:28px}
</style></head><body>

<header><div class="wrap">
  <div class="brand">
    <h1>Nexus Commerce</h1>
    <small id="shop">connecting</small>
  </div>
  <div class="switchboard">
    <button class="sw" id="btn-run"><span class="eyebrow">Cycle</span><b id="run-label">Run now</b></button>
    <button class="sw" id="btn-dry"><span class="eyebrow">Writes</span><b id="dry-label">--</b></button>
    <button class="sw" id="btn-halt"><span class="eyebrow">Kill switch</span><b id="halt-label">--</b></button>
    <div class="sw" style="cursor:default"><span class="eyebrow">Brain</span><b id="brain" style="color:var(--data)">--</b></div>
  </div>
</div></header>

<div class="wrap">
  <section>
    <h2>Position</h2>
    <div class="grid" id="kpis"></div>
    <svg class="spark" id="spark" viewBox="0 0 600 56" preserveAspectRatio="none" aria-label="Revenue by cycle"></svg>
  </section>

  <section>
    <h2>Ledger</h2>
    <div class="ledger" id="ledger"></div>
  </section>

  <section>
    <h2>Briefing</h2>
    <div id="report"></div>
  </section>

  <section>
    <h2>Journal</h2>
    <div class="jrn" id="journal"></div>
  </section>

  <footer>#HACK_THE_WORLD</footer>
</div>

<script>
const $ = id => document.getElementById(id);
const TOKEN = "__NEXUS_TOKEN__";
const H = {"Content-Type":"application/json","X-Nexus-Token":TOKEN};
const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
let STATE = null;

function fmtMoney(v, cur){
  const sym = {USD:"$",EUR:"\u20ac",GBP:"\u00a3",CAD:"C$",AUD:"A$"}[cur] || "";
  return sym + Number(v || 0).toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2});
}

function kpi(label, value, delta){
  let d = '<span class="d flat">no prior cycle</span>';
  if (delta && delta.pct != null){
    const cls = delta.pct > 0 ? "up" : (delta.pct < 0 ? "down" : "flat");
    const sign = delta.pct > 0 ? "+" : "";
    d = '<span class="d ' + cls + '">' + sign + delta.pct.toFixed(1) + '%</span>';
  }
  return '<div class="kpi"><div class="eyebrow">' + esc(label) + '</div><div class="v">' +
         esc(value) + '</div>' + d + '</div>';
}

function drawSpark(history){
  const svg = $("spark");
  const pts = (history || []).filter(h => h.revenue != null);
  if (pts.length < 2){ svg.innerHTML = ''; return; }
  const vals = pts.map(p => p.revenue);
  const max = Math.max(...vals), min = Math.min(...vals);
  const span = (max - min) || 1;
  const step = 600 / (pts.length - 1);
  const coords = vals.map((v,i) => [i*step, 52 - ((v-min)/span)*46]);
  const line = coords.map(c => c[0].toFixed(1)+','+c[1].toFixed(1)).join(' ');
  const area = '0,56 ' + line + ' 600,56';
  svg.innerHTML =
    '<polygon points="'+area+'" fill="rgba(77,255,159,.10)"/>' +
    '<polyline points="'+line+'" fill="none" stroke="var(--phos)" stroke-width="1.5"/>' +
    '<circle cx="'+coords[coords.length-1][0].toFixed(1)+'" cy="'+coords[coords.length-1][1].toFixed(1)+
    '" r="3" fill="var(--phos)"/>';
}

function renderLedger(actions){
  const el = $("ledger");
  if (!actions || !actions.length){
    el.innerHTML = '<div class="empty"><b>NO ACTIONS YET</b>Run a cycle and the agent will log every ' +
                   'decision here \u2014 what it did, what it skipped, and why.</div>';
    return;
  }
  el.innerHTML = actions.map(a => {
    let params = {}; try { params = JSON.parse(a.params || "{}"); } catch(e){}
    const pending = a.status === "awaiting_approval";
    const label = (a.target_label || a.target || "").slice(0, 60);
    return '<div class="row" data-s="'+esc(a.status)+'">' +
      '<div class="t">' + esc(a.kind.replace(/_/g," ")) + (label ? ' \u00b7 ' + esc(label) : '') + '</div>' +
      '<div class="m">' + esc(a.reason || "") + '</div>' +
      '<div style="margin-top:5px"><span class="tag">' + esc(a.status.replace(/_/g," ")) + '</span> ' +
      '<span class="tag">' + (a.dry_run ? 'dry run' : 'live') + '</span> ' +
      '<span class="tag">' + esc((a.ts||"").slice(5,16).replace("T"," ")) + '</span></div>' +
      (pending ? '<div class="approve"><button onclick="act(' + a.id + ',1)">Approve</button>' +
                 '<button class="no" onclick="act(' + a.id + ',0)">Reject</button></div>' : '') +
      '</div>';
  }).join('');
}

async function act(id, yes){
  await fetch(yes ? "/api/approve" : "/api/reject",
    {method:"POST", headers:H, body:JSON.stringify({id})});
  refresh();
}

async function toggle(path, on){
  await fetch(path, {method:"POST", headers:H,
                     body:JSON.stringify({on})});
  refresh();
}

function render(s){
  STATE = s;
  $("shop").textContent = (s.shop || "") + " \u00b7 " + s.mode;
  $("brain").textContent = (s.brain || "").split(" ")[0];

  $("dry-label").textContent = s.dry_run ? "Simulated" : "Live";
  $("btn-dry").dataset.on = s.dry_run ? "safe" : "live";
  $("halt-label").textContent = s.halted ? "Frozen" : "Armed";
  $("btn-halt").dataset.on = s.halted ? "warn" : "safe";

  const snap = s.snapshot;
  if (!snap){
    $("kpis").innerHTML = '<div class="empty" style="grid-column:1/-1"><b>NO DATA YET</b>' +
      'Press <em>Run now</em>. The agent will read the store, form a view, and file a briefing.</div>';
  } else {
    const cur = snap.currency || "USD";
    const d = s.deltas || {};
    $("kpis").innerHTML =
      kpi("Revenue \u00b7 " + snap.window_days + "d", fmtMoney(snap.revenue, cur), d.revenue) +
      kpi("Orders", snap.orders, d.orders) +
      kpi("AOV", fmtMoney(snap.aov, cur), d.aov) +
      kpi("Repeat", (snap.repeat_rate_pct || 0) + "%", d.repeat_rate_pct);
  }
  drawSpark(s.history);
  renderLedger(s.actions);

  const rep = s.report;
  $("report").innerHTML = rep
    ? '<div class="report">' + esc(rep.body) + '</div>'
    : '<div class="empty"><b>NO BRIEFING FILED</b>Every cycle writes one: what moved, what it cost you, ' +
      'and the one thing only you can do.</div>';

  $("journal").innerHTML = (s.journal || []).slice(0,12)
    .map(j => '<div>' + esc((j.ts||"").slice(5,16).replace("T"," ")) + '  ' + esc(j.message) + '</div>').join('')
    || '<div style="color:var(--ink)">Quiet.</div>';
}

async function refresh(){
  try {
    const r = await fetch("/api/state", {headers:H});
    render(await r.json());
  } catch(e){
    $("shop").textContent = "agent offline";
  }
}

$("btn-run").onclick = async () => {
  $("run-label").innerHTML = '<span class="pulse"></span>Running';
  await fetch("/api/run", {method:"POST", headers:H});
  setTimeout(() => { $("run-label").textContent = "Run now"; refresh(); }, 4000);
};
$("btn-dry").onclick = () => {
  const goingLive = STATE && STATE.dry_run;
  if (goingLive && !confirm("Switch to LIVE writes? The agent will change your real store.")) return;
  toggle("/api/dryrun", !(STATE && STATE.dry_run) ? true : false);
};
$("btn-halt").onclick = () => toggle("/api/halt", !(STATE && STATE.halted));

refresh();
setInterval(refresh, 5000);
</script></body></html>
"""


# --------------------------------------------------------------------------
# cli
# --------------------------------------------------------------------------

def print_report(store):
    rep = store.latest_report()
    if not rep:
        log("no report yet - run a cycle first", "REPORT")
        return
    print("\n" + rep["body"] + "\n")


def main():
    ap = argparse.ArgumentParser(description="NEXUS COMMERCE - autonomous Shopify operations agent")
    ap.add_argument("command", choices=["init", "run", "loop", "serve", "demo", "report", "approve", "halt", "resume"])
    ap.add_argument("id", nargs="?", help="action id (for approve)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int)
    ap.add_argument("--interval", type=int, help="minutes between cycles in loop mode")
    ap.add_argument("--live", action="store_true", help="disable dry run for this process")
    ap.add_argument("--no-serve", action="store_true", help="demo without the dashboard")
    args = ap.parse_args()

    if args.command == "init":
        write_default_config()
        os.makedirs(REPORT_DIR, exist_ok=True)
        print("\nNext:\n"
              "  1. Shopify admin -> Settings -> Apps and sales channels -> Develop apps -> Create an app\n"
              "  2. Configure Admin API scopes, install it, copy the shpat_ token into config.json\n"
              "  3. export ANTHROPIC_API_KEY=... (optional - the agent falls back to rules without it)\n"
              "  4. python3 shopify_agent.py demo   <- try the whole loop with no store\n")
        return

    if args.command == "halt":
        with open(HALT_FILE, "w") as fh:
            fh.write(iso(utcnow()))
        log("writes frozen - HALT file created", "SAFETY")
        return
    if args.command == "resume":
        if os.path.exists(HALT_FILE):
            os.remove(HALT_FILE)
        log("writes re-armed", "SAFETY")
        return

    cfg = load_config()
    if args.live:
        cfg["policy"]["dry_run"] = False
    port = args.port or int(cfg.get("dashboard_port", 8420))

    if args.command == "report":
        print_report(Store())
        return

    demo = args.command == "demo"
    try:
        agent = Agent(cfg, demo=demo)
    except AgentError as e:
        log(str(e), "ERROR")
        log("try: python3 shopify_agent.py demo   (runs the full loop with a mock store)", "HINT")
        sys.exit(1)

    if args.command == "approve":
        if not args.id:
            log("usage: approve <action id>", "ERROR")
            sys.exit(1)
        print(json.dumps(agent.approve(int(args.id)), indent=2, default=str))
        return

    if args.command == "run":
        agent.cycle()
        print_report(agent.store)
        return

    if args.command == "demo":
        log("demo mode: mock store, dry run forced on", "AGENT")
        agent.cfg["policy"]["dry_run"] = True
        agent.cycle()
        print_report(agent.store)
        if args.no_serve:
            return
        serve(agent, args.host, port)
        return

    if args.command == "serve":
        serve(agent, args.host, port)
        return

    if args.command == "loop":
        interval = (args.interval or int(cfg.get("loop_interval_minutes", 180))) * 60
        threading.Thread(target=serve, args=(agent, args.host, port), daemon=True).start()
        log("autonomous loop every %d min - ctrl-c to stop" % (interval // 60), "AGENT")
        while True:
            try:
                agent.cycle()
            except AgentError as e:
                log(str(e), "ERROR")
                agent.store.journal("error", str(e))
            except KeyboardInterrupt:
                log("stopped", "AGENT")
                return
            time.sleep(interval)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print()
        log("interrupted", "AGENT")
