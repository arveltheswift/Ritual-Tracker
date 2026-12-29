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
EXCHANGE = ["Currency", "Ritual", "Fragments", "Abyss", "Expedition", "Delirium", "Breach",
            "UncutGems", "LineageSupportGems", "Essences", "SoulCores", "Idols", "Runes", "Verisium", "Forgemarks"]
UNIQUES = ["UniqueAccessories", "UniqueArmours", "UniqueWeapons", "UniqueJewels",
           "UniqueFlasks", "UniqueCharms", "UniqueSanctumRelics", "UniqueTablets", "PrecursorTablets"]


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


FEED = "https://web.poecdn.com/api/currency-exchange/poe2/"   # GGG's public exchange history
NAMES = "https://repoe-fork.github.io/poe2/base_items.min.json"  # turns item ids into names
HUBS = {"Divine Orb": "div", "Exalted Orb": "ex", "Chaos Orb": "chaos"}


def download(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def find_flips(league):
    """Looks for items that trade for more in one currency than another."""
    names = {key: item["name"] for key, item in download(NAMES).items()}
    hour = (int(time.time()) // 3600 - 1) * 3600  # last finished hour
    for back in range(4):
        markets = [m for m in download(FEED + str(hour - back * 3600))["markets"] if m["league"] == league]
        if markets:
            hour -= back * 3600
            break

    # price[item][hub] = (average hub currency paid per item, number of items traded,
    #                     [lowest, highest] rate that hour, lowest item stock, lowest hub stock)
    price = {}
    for market in markets:
        pair = market.get("market_pair") or market["market_id"].split("|")
        traded = market.get("volume_traded", {})
        stock = market.get("lowest_stock", {})
        for item, hub in (pair, pair[::-1]):
            hub_name, item_name = names.get(hub), names.get(item)
            if hub_name in HUBS and item_name and traded.get(item) and traded.get(hub):
                average = traded[hub] / traded[item]
                rates = [average]
                for key in ("lowest_ratio", "highest_ratio"):
                    ratio = market.get(key, {})
                    if ratio.get(item) and ratio.get(hub):
                        rates.append(ratio[hub] / ratio[item])
                price.setdefault(item_name, {})[HUBS[hub_name]] = (
                    average, traded[item], [min(rates), max(rates)], stock.get(item, 0), stock.get(hub, 0))

    # What each hub currency is worth in Exalted, from the same hour
    worth = {"ex": 1, "div": price["Divine Orb"]["ex"][0], "chaos": price["Chaos Orb"]["ex"][0]}

    flips = []
    for name, by_hub in price.items():
        if name in HUBS:
            continue
        usable = {h: p for h, p in by_hub.items()
                  if p[1] >= 20 and p[0] * p[1] * worth[h] >= worth["div"] * 3}  # skip tiny markets
        if len(usable) < 2:
            continue
        in_ex = {h: p[0] * worth[h] for h, p in usable.items()}
        buy, sell = min(in_ex, key=in_ex.get), max(in_ex, key=in_ex.get)
        profit = (in_ex[sell] / in_ex[buy] - 1) * 100
        if 3 <= profit <= 100:  # bigger gaps are almost always odd trades
            # profit in Exalted for a batch that sells for about 1 Divine (what the app shows)
            qty = max(1, round(worth["div"] / in_ex[sell]))
            # cautious: both trades land halfway between the average and the worst rate
            paid = (usable[buy][0] + usable[buy][2][1]) / 2 * worth[buy]
            got = (usable[sell][0] + usable[sell][2][0]) / 2 * worth[sell]
            flips.append({"cautious": round((got / paid - 1) * 100, 1),
                          "buyStock": usable[buy][3], "sellStock": usable[sell][4], "gain": round(qty * (in_ex[sell] - in_ex[buy]), 1), "name": name, "buy": buy, "sell": sell, "buyPrice": usable[buy][0],
                          "sellPrice": usable[sell][0], "profit": round(profit, 1),
                          "volume": min(usable[buy][1], usable[sell][1])})
    flips.sort(key=lambda f: f["gain"], reverse=True)
    print(f"Flips: {len(markets)} markets, {len(price)} items priced, {len(flips)} flips found")
    return {"hour": hour, "worth": worth, "list": flips[:150]}


def update():
    league = get("/leagues")[0]["id"]  # first entry is the current league
    items, core = {}, None
    cats, change, thin = {}, {}, []
    icons, history = {}, {}

    def picture(name, path):
        if path:  # paths without a domain live on the game's own image server
            icons[name] = path if path.startswith("http") else "https://web.poecdn.com" + path

    def trend(name, line):
        spark = line.get("sparkline") or line.get("sparkLine") or {}
        if spark.get("totalChange") is not None:
            change[name] = round(spark["totalChange"])
        points = [p for p in (spark.get("data") or []) if p is not None]
        if len(points) > 1:  # % change since the start of the last 7 days
            history[name] = [round(p, 1) for p in points]

    for kind in EXCHANGE:
        fetch = get if kind == "Currency" else try_get  # the rates come from Currency
        data = fetch("/exchange/current/overview", league=league, type=kind)
        if data is None:
            continue
        time.sleep(1)  # be gentle with poe.ninja
        core = core or data["core"]
        names = {i["id"]: i["name"] for i in (data.get("items") or []) + (data["core"].get("items") or [])}
        for i in (data.get("items") or []) + (data["core"].get("items") or []):
            picture(i["name"], i.get("image") or i.get("icon"))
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
            picture(name, line.get("icon") or line.get("image"))
            trend(name, line)
            if line.get("listingCount", 0) < 5:
                thin.append(name)  # too few listings to trust in the market list

    ex_div, ex_chaos = ex_per(core, "divine"), ex_per(core, "chaos")
    if not ex_div > ex_chaos > 1:
        raise ValueError(f"Rates look wrong (Divine={ex_div}, Chaos={ex_chaos}); not saving.")

    try:
        flips = find_flips(league)
    except Exception as error:  # a flip problem must not lose the prices
        print("Skipped flips:", repr(error))
        flips = None

    result = {"ts": int(time.time()), "flips": flips, "updated": datetime.now().strftime("%d %b %Y %H:%M"), "league": league,
              "exPerDiv": round(ex_div, 2), "exPerChaos": round(ex_chaos, 2), "items": items, "cats": cats, "change": change, "thin": thin, "icons": icons, "history": history}
    out = Path(__file__).with_name("prices.js")
    out.write_text("window.LIVE_PRICES = " + json.dumps(result) + ";", encoding="utf-8")
    print(f"History: {len(history)}, for example {next(iter(history.values()), None)}")
    print(f"Pictures: {len(icons)}, for example {next(iter(icons.values()), None)}")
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
