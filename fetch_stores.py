#!/usr/bin/env python3
"""
Fetch grocery store locations for major national chains in NYC from Overpass API.
Uses only the Python standard library — no pip install needed.

Run once:
    python fetch_stores.py

Then open index.html in any browser.
"""

import json
import math
import os
import sys
import urllib.parse
import urllib.request
from collections import Counter

OVERPASS_URL = "https://overpass-api.de/api/interpreter"

# Use NYC's OSM administrative boundary (relation 175905) so we don't bleed into NJ.
# area(3600175905) = the area derived from NYC's OSM relation.
QUERY = """
[out:json][timeout:90];
area(3600175905)->.nyc;
(
  node["shop"~"supermarket|grocery|wholesale|department_store|hypermarket"](area.nyc);
  way["shop"~"supermarket|grocery|wholesale|department_store|hypermarket"](area.nyc);
);
out center tags;
""".strip()

# National chains to include, with display color.
# Keys are canonical display names; aliases handle OSM tag variations.
NATIONAL_CHAINS = {
    "Whole Foods Market": {"color": "#2E7D32"},
    "Trader Joe's":       {"color": "#C62828"},
    "ALDI":               {"color": "#1A237E"},
    "Costco":             {"color": "#E65100"},
    "BJ's Wholesale Club":{"color": "#6A1B9A"},
    "Stop & Shop":        {"color": "#AD1457"},
    "ShopRite":           {"color": "#558B2F"},
    "Lidl":               {"color": "#0277BD"},
    "Walmart":            {"color": "#1565C0"},
    "Target":             {"color": "#B71C1C"},
    "Wegmans":            {"color": "#4527A0"},
    "Sprouts Farmers Market": {"color": "#827717"},
    "Kroger":             {"color": "#1B5E20"},
    "Publix":             {"color": "#00695C"},
    "Safeway":            {"color": "#880E4F"},
    "Albertsons":         {"color": "#37474F"},
    "H-E-B":              {"color": "#BF360C"},
    "Giant Food":         {"color": "#004D40"},
    "Food Lion":          {"color": "#78002E"},
    "Harris Teeter":      {"color": "#00838F"},
    "Meijer":             {"color": "#283593"},
    "Winn-Dixie":         {"color": "#F57F17"},
}

# OSM brand/operator/name tag value (lowercased) -> canonical chain name
ALIAS_MAP = {
    # Whole Foods
    "whole foods market": "Whole Foods Market",
    "whole foods":        "Whole Foods Market",
    # Trader Joe's
    "trader joe's":  "Trader Joe's",
    "trader joes":   "Trader Joe's",
    # ALDI
    "aldi":       "ALDI",
    "aldi foods": "ALDI",
    # Costco
    "costco":           "Costco",
    "costco wholesale": "Costco",
    # BJ's
    "bj's wholesale club": "BJ's Wholesale Club",
    "bj's":                "BJ's Wholesale Club",
    "bjs wholesale club":  "BJ's Wholesale Club",
    "bjs":                 "BJ's Wholesale Club",
    # Stop & Shop
    "stop & shop":  "Stop & Shop",
    "stop and shop": "Stop & Shop",
    # ShopRite
    "shoprite":  "ShopRite",
    "shop-rite": "ShopRite",
    "shop rite": "ShopRite",
    # Lidl
    "lidl": "Lidl",
    # Walmart
    "walmart":                    "Walmart",
    "wal-mart":                   "Walmart",
    "walmart supercenter":        "Walmart",
    "walmart neighborhood market": "Walmart",
    # Target
    "target": "Target",
    # Wegmans
    "wegmans":             "Wegmans",
    "wegmans food markets": "Wegmans",
    # Sprouts
    "sprouts":                 "Sprouts Farmers Market",
    "sprouts farmers market":  "Sprouts Farmers Market",
    # Others
    "kroger":         "Kroger",
    "publix":         "Publix",
    "safeway":        "Safeway",
    "albertsons":     "Albertsons",
    "h-e-b":          "H-E-B",
    "heb":            "H-E-B",
    "giant":          "Giant Food",
    "giant food":     "Giant Food",
    "giant food stores": "Giant Food",
    "food lion":      "Food Lion",
    "harris teeter":  "Harris Teeter",
    "meijer":         "Meijer",
    "winn-dixie":     "Winn-Dixie",
    "winn dixie":     "Winn-Dixie",
}


def fetch_from_overpass():
    print("Querying Overpass API... (this may take 20-40 seconds)")
    data = urllib.parse.urlencode({"data": QUERY}).encode()
    req = urllib.request.Request(
        OVERPASS_URL, data=data,
        headers={"User-Agent": "NYC-Grocery-Chain-Map/1.0 (educational project)"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        result = json.loads(resp.read().decode())
    print(f"Received {len(result['elements'])} raw OSM elements.")
    return result["elements"]


def get_lat_lon(element):
    if element["type"] == "node":
        return element.get("lat"), element.get("lon")
    if element["type"] == "way":
        center = element.get("center", {})
        return center.get("lat"), center.get("lon")
    return None, None


def match_chain(tags):
    """Return canonical chain name if this store is a national chain, else None."""
    for field in ("brand", "operator", "name"):
        val = tags.get(field, "").strip().lower()
        if val in ALIAS_MAP:
            return ALIAS_MAP[val]
    return None


def build_address(tags):
    parts = []
    number = tags.get("addr:housenumber", "").strip()
    street = tags.get("addr:street", "").strip()
    if number and street:
        parts.append(f"{number} {street}")
    elif street:
        parts.append(street)
    borough = (
        tags.get("addr:city")
        or tags.get("addr:suburb")
        or tags.get("addr:neighbourhood")
        or ""
    ).strip()
    if borough:
        parts.append(borough)
    return ", ".join(parts)


def haversine_m(lat1, lon1, lat2, lon2):
    """Approximate distance in metres between two lat/lon points."""
    R = 6_371_000
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    return R * 2 * math.asin(math.sqrt(a))


def geo_deduplicate(stores, threshold_m=80):
    """
    Remove stores that are within threshold_m metres of an already-kept store
    of the same chain. OSM sometimes represents the same real-world location as
    both a node (point) and a way (building outline), giving duplicate hits.
    Prefer the entry with an address when there's a clash.
    """
    kept = []
    for store in sorted(stores, key=lambda s: (s["chain"], -len(s["address"]))):
        duplicate = False
        for k in kept:
            if k["chain"] != store["chain"]:
                continue
            if haversine_m(k["lat"], k["lon"], store["lat"], store["lon"]) < threshold_m:
                duplicate = True
                break
        if not duplicate:
            kept.append(store)
    return kept


def main():
    elements = fetch_from_overpass()

    stores = []
    seen = set()

    for el in elements:
        tags = el.get("tags", {})
        chain = match_chain(tags)
        if not chain:
            continue

        el_key = f"{el['type']}/{el['id']}"
        if el_key in seen:
            continue
        seen.add(el_key)

        lat, lon = get_lat_lon(el)
        if lat is None or lon is None:
            continue

        stores.append({
            "chain":   chain,
            "name":    tags.get("name", chain),
            "lat":     round(lat, 6),
            "lon":     round(lon, 6),
            "address": build_address(tags),
        })

    before = len(stores)
    stores = geo_deduplicate(stores)
    removed = before - len(stores)
    if removed:
        print(f"Removed {removed} geographic duplicates (same chain within 80m).")

    # --- Summary ---
    counts = Counter(s["chain"] for s in stores)
    print("\nChains found in NYC:")
    for chain, n in sorted(counts.items(), key=lambda x: -x[1]):
        print(f"  {n:3d}  {chain}")
    if not counts:
        print("  (none — check that OSM brand tags match ALIAS_MAP)")
    print(f"\nTotal: {len(stores)} stores across {len(counts)} chains")

    # Only emit chains that actually have stores
    found_chains = {
        name: NATIONAL_CHAINS[name]
        for name in counts
        if name in NATIONAL_CHAINS
    }

    os.makedirs("data", exist_ok=True)
    out_path = os.path.join("data", "stores.js")
    payload = {"chains": found_chains, "stores": stores}
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("window.STORE_DATA = ")
        json.dump(payload, f, indent=2, ensure_ascii=False)
        f.write(";\n")

    print(f"\nWrote {out_path}  —  open index.html in a browser to view the map.")


if __name__ == "__main__":
    main()
