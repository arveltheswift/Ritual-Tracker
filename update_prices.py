"""Fetches PoE2 prices from poe.ninja and writes prices.js next to this file.

Run once:        python update_prices.py
Keep updating:   python update_prices.py --watch     (Ctrl+C to stop)
"""
import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = "https://poe.ninja/poe2/api/economy"
# poe.ninja asks for a descriptive name with a contact. Put your email here if you like.
USER_AGENT = "PoE2RitualTracker/1.0 (personal use)"
EXCHANGE = ["Currency", "Ritual", "Fragments", "Abyss", "Expedition", "Delirium", "Breach"]
UNIQUES = ["UniqueAccessories", "UniqueArmours", "UniqueWeapons", "UniqueJewels"]


def get(path, **params):
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(1, 5):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except OSError:  # dropped connection, timeout, temporary server error
            if attempt == 4:
                raise
            time.sleep(attempt * 3)


def try_get(path, **params):
    """Like get, but a category that keeps failing is skipped instead of losing everything."""
    try:
        return get(path, **params)
    except (OSError, ValueError) as error:
        print(f"Skipped {params.get('type')}: {error!r}")
        return None


def ex_per(core, currency):
    """How many Exalted Orbs one unit of `currency` is worth."""
    rates = dict(core["rates"])
    rates[core["primary"]] = 1
    # rates = how many of each currency equal 1 primary currency
    return rates["exalted"] / rates[currency]


def update():
    league = get("/leagues")[0]["id"]  # first entry is the current league
    items, core = {}, None
    cats, change, thin = {}, {}, []

    def trend(name, line):
        spark = line.get("sparkline") or line.get("sparkLine") or {}
        if spark.get("totalChange") is not None:
            change[name] = round(spark["totalChange"])

    for kind in EXCHANGE:
        fetch = get if kind == "Currency" else try_get  # the rates come from Currency
        data = fetch("/exchange/current/overview", league=league, type=kind)
        if data is None:
            continue
        time.sleep(1)  # be gentle with poe.ninja
        core = core or data["core"]
        names = {i["id"]: i["name"] for i in (data.get("items") or []) + (data["core"].get("items") or [])}
        for line in data["lines"]:
            if line["id"] in names and line.get("primaryValue") is not None:
                primary = data["core"]["primary"]
                items[names[line["id"]]] = line["primaryValue"] * ex_per(data["core"], primary)
                cats[names[line["id"]]] = kind
                trend(names[line["id"]], line)
        print(f"{kind}: {len(data['lines'])} lines, {sum(l['id'] in names for l in data['lines'])} named")

    for kind in UNIQUES:
        data = try_get("/stash/current/item/overview", league=league, type=kind)
        if data is None:
            continue
        time.sleep(1)
        unique_core = data.get("core") or core
        best = {}  # an item can have variants: keep the most commonly listed one
        for line in data["lines"]:
            if line.get("corrupted"):
                continue
            name = line["name"]
            if name not in best or line.get("listingCount", 0) > best[name].get("listingCount", 0):
                best[name] = line
        for name, line in best.items():
            items[name] = line["primaryValue"] * ex_per(unique_core, unique_core["primary"])
            cats[name] = "Uniques"
            trend(name, line)
            if line.get("listingCount", 0) < 5:
                thin.append(name)  # too few listings to trust in the market list

    ex_div, ex_chaos = ex_per(core, "divine"), ex_per(core, "chaos")
    if not ex_div > ex_chaos > 1:
        raise ValueError(f"Rates look wrong (Divine={ex_div}, Chaos={ex_chaos}); not saving.")

    result = {"updated": datetime.now().strftime("%d %b %Y %H:%M"), "league": league,
              "exPerDiv": round(ex_div, 2), "exPerChaos": round(ex_chaos, 2), "items": items, "cats": cats, "change": change, "thin": thin}
    out = Path(__file__).with_name("prices.js")
    out.write_text("window.LIVE_PRICES = " + json.dumps(result) + ";", encoding="utf-8")
    print(f"Saved {len(items)} prices ({league}). 1 Divine = {ex_div:.0f} Ex, 1 Chaos = {ex_chaos:.1f} Ex")


while True:
    try:
        update()
    except Exception as error:
        print("Could not update prices:", repr(error))
        if "--watch" not in sys.argv:
            sys.exit(1)
    if "--watch" not in sys.argv:
        break
    time.sleep(900)  # 15 minutes
