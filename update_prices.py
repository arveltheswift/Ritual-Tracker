"""Fetches PoE2 prices from poe.ninja and writes prices.js next to this file.

Run once:        python update_prices.py
Keep updating:   python update_prices.py --watch     (Ctrl+C to stop)
"""
from statistics import median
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


SITE = "https://arveltheswift.github.io/Ritual-Tracker/"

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


def add_speed(flips, markets, hour, league, names):
    """How fast each side of a flip trades: the average of the last 6 hours, and what is already listed."""
    ids = {name: key for key, name in names.items() if name in HUBS or name in {f["name"] for f in flips}}
    orbs = {short: ids[name] for name, short in HUBS.items()}
    past = [markets]
    for back in range(1, 6):
        try:
            past.append([m for m in download(FEED + str(hour - back * 3600))["markets"] if m["league"] == league])
        except Exception as error:
            print("Skipped an hour for trade speed:", repr(error))
    by_pair = []
    for one_hour in past:
        by_pair.append({frozenset(m.get("market_pair") or m["market_id"].split("|")): m for m in one_hour})
    for flip in flips:
        item = ids[flip["name"]]
        # buying: you hand over currency. selling: you hand over items.
        for side, hub, give in (("buy", orbs[flip["buy"]], orbs[flip["buy"]]), ("sell", orbs[flip["sell"]], item)):
            pair = frozenset((item, hub))
            volumes = [h.get(pair, {}).get("volume_traded", {}).get(give, 0) for h in by_pair]
            flip[side + "PerHour"] = round(sum(volumes) / len(volumes), 2)
            flip[side + "Queue"] = by_pair[0].get(pair, {}).get("lowest_stock", {}).get(give, 0)
            flip[side + "Hours"] = sum(v > 0 for v in volumes)
        flip["hoursChecked"] = len(by_pair)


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
    add_speed(flips[:150], markets, hour, league, names)
    for flip in flips[:5]:
        print("SPEED", {k: flip[k] for k in ("name", "buyPerHour", "buyQueue", "sellPerHour", "sellQueue", "sellHours")})
    return {"hour": hour, "worth": worth, "list": flips[:150]}


def hour_prices(markets, names):
    """One hour of exchange trades as {item: [average price in Exalted, items traded]}."""
    totals = {}  # item -> {hub: [hub currency traded, items traded]}
    for market in markets:
        pair = market.get("market_pair") or market["market_id"].split("|")
        traded = market.get("volume_traded", {})
        for item, hub in (pair, pair[::-1]):
            hub_name, item_name = names.get(hub), names.get(item)
            if hub_name in HUBS and item_name and traded.get(item) and traded.get(hub):
                totals.setdefault(item_name, {})[HUBS[hub_name]] = [traded[hub], traded[item]]
    try:
        worth = {"ex": 1}
        for hub, orb in (("div", "Divine Orb"), ("chaos", "Chaos Orb")):
            paid, got = totals[orb]["ex"]
            worth[hub] = paid / got
    except KeyError:
        return {}
    out = {"Divine Orb": [worth["div"], 1]}  # the yardstick for trends
    for name, by_hub in totals.items():
        if name not in HUBS:
            units = sum(t[1] for t in by_hub.values())
            out[name] = [round(sum(t[0] * worth[h] for h, t in by_hub.items()) / units, 3), units]
    return out


def collect_history(league):
    """The last 7 days, hour by hour. Keeps what the last run published and adds the new hours."""
    try:
        old = download(SITE + "history.json")
        hours = old["hours"] if old["league"] == league else {}
    except Exception as error:
        print("No earlier history:", repr(error))
        hours = {}
    newest = (int(time.time()) // 3600 - 1) * 3600
    wanted = [newest - i * 3600 for i in range(168)]
    hours = {k: v for k, v in hours.items() if int(k) >= wanted[-1] and "Divine Orb" in v}
    names, added, started = None, 0, time.time()
    for hour in wanted:
        if str(hour) in hours or time.time() - started > 240:
            continue
        try:
            names = names or {key: item["name"] for key, item in download(NAMES).items()}
            found = hour_prices([m for m in download(FEED + str(hour))["markets"] if m["league"] == league], names)
        except Exception as error:
            print("Stopped filling history:", repr(error))
            break  # the next run carries on
        if found:
            hours[str(hour)] = found
            added += 1
        time.sleep(0.3)
    Path(__file__).with_name("history.json").write_text(json.dumps({"league": league, "hours": hours}), encoding="utf-8")
    print(f"Trend history: {len(hours)} hours stored, {added} new")
    return hours


def find_trends(hours, yard="Divine Orb"):
    """Looks for a time of day when an item is usually cheap, and one when it is usually dear."""
    # Prices are measured in the yardstick (Divine or Mirror), so Exalted losing or gaining value does not look like a pattern
    series = {}
    for hour, items in hours.items():
        for name, (price, units) in items.items():
            if name not in ("Divine Orb", yard) and yard in items:
                series.setdefault(name, {})[int(hour)] = (price / items[yard][0], units)
    priced = [h for h in hours if yard in hours[h]]
    unit = hours[max(priced, key=int)][yard][0] if priced else 0  # Exalted per yardstick now
    divine = hours[max(hours, key=int)]["Divine Orb"][0] if hours else 0
    out = []
    for name, points in series.items():
        traded = sum(units for _, units in points.values())
        if len(points) < 72 or traded < 200:
            continue  # too little trading to read anything into
        grouped = {}  # (day, 3 hour block) -> prices
        for hour, (price, _) in points.items():
            grouped.setdefault((hour // 86400, hour % 86400 // 10800), []).append(price)
        blocks = {key: median(v) for key, v in grouped.items()}
        days = {}
        for (day, block), price in blocks.items():
            days.setdefault(day, []).append(price)
        level = {day: median(v) for day, v in days.items() if len(v) >= 6}
        relative = {}  # block -> price compared with the rest of that day
        for (day, block), price in blocks.items():
            if day in level:
                relative.setdefault(block, []).append(price / level[day])
        typical = {block: median(v) for block, v in relative.items() if len(v) >= 3}
        if len(typical) < 6:
            continue
        buy, sell = min(typical, key=typical.get), max(typical, key=typical.get)
        # What buying in one block and selling at the next dear block would really have made
        results = []
        for (day, block), price in blocks.items():
            later = (day if sell > buy else day + 1, sell)
            if block == buy and later in blocks:
                results.append(blocks[later] / price - 1)
        if len(results) < 3:
            continue
        gain = median(results) * 100
        wins = sum(r > 0 for r in results)
        now = level[max(level)]
        # Fair test: pick the times from the older days only, then try them on the last 3 days
        last_day = max(day for day, _ in blocks)
        older = {}
        for block, values in relative.items():
            early = [blocks[d, b] / level[d] for d, b in blocks if b == block and d in level and d <= last_day - 3]
            if len(early) >= 2:
                older[block] = median(early)
        tested = []
        if len(older) >= 6:
            cheap, dear = min(older, key=older.get), max(older, key=older.get)
            for (day, block), price in blocks.items():
                later = (day if dear > cheap else day + 1, dear)
                if day > last_day - 3 and block == cheap and later in blocks:
                    tested.append(blocks[later] / price - 1)
        value = traded * 24 / len(points) * now * unit  # Exalted traded per day
        solid = (len(results) >= 6 and wins >= len(results) - 1 and 5 <= gain <= 60
                 and len(tested) >= 2 and median(tested) > 0.02 and value >= 100 * divine)  # only busy items: 100 Divine a day or more
        out.append({"name": name, "buyHour": buy * 3, "sellHour": sell * 3, "buy": round(now * typical[buy] * unit, 2),
                    "sell": round(now * typical[sell] * unit, 2), "last": round(points[max(points)][0] * unit, 2), "gain": round(gain, 1),
                    "wins": wins, "days": len(results), "daily": round(traded * 24 / len(points)), "solid": solid})
    out.sort(key=lambda t: (t["solid"], t["wins"] / t["days"], t["gain"]), reverse=True)
    print(f"Trends: {len(out)} items checked, {sum(t['solid'] for t in out)} with a steady daily pattern")
    print("Example:", [t for t in out if "Netol" in t["name"] and "Embrace" in t["name"]] + out[:4])
    return out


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

    try:
        hours = collect_history(league)
        trends = find_trends(hours)
        in_mirrors = find_trends(hours, "Mirror of Kalandra")
        mirror = [v["Mirror of Kalandra"][0] / v["Divine Orb"][0] for k, v in sorted(hours.items(), key=lambda h: int(h[0]))
                  if "Mirror of Kalandra" in v]  # Divine per Mirror, oldest first
        mirror = {"now": round(mirror[-1]), "low": round(min(mirror)), "high": round(max(mirror)), "start": round(mirror[0])}
        print("Mirror:", mirror)
    except Exception as error:
        print("Skipped trends:", repr(error))
        trends = in_mirrors = mirror = None

    result = {"ts": int(time.time()), "trends": trends, "mirrorTrends": in_mirrors, "mirror": mirror, "flips": flips, "updated": datetime.now().strftime("%d %b %Y %H:%M"), "league": league,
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
