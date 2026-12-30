"""Turn TravianZ HTML pages into plain Python data. No network access here."""
import re

from bs4 import BeautifulSoup

from .names import canon

RESOURCES = ("wood", "clay", "iron", "crop")

# Resource-bar cell ids in res.tpl: l4=wood, l3=clay, l2=iron, l1=crop.
_RES_CELL = {"wood": "l4", "clay": "l3", "iron": "l2", "crop": "l1"}

FIELD_KIND = {"Woodcutter": "wood", "Clay Pit": "clay", "Iron Mine": "iron", "Cropland": "crop",
              "Gold Mine": "gold"}   # gold mines: village gold, fields 45/46 (or a converted field)
FIELD_SLOTS = set(range(1, 19)) | {45, 46}

# e.g. "Woodcutter Level 3" or "Woodcutter Level 3 (upgrade in progress)"
_LEVEL_TITLE = re.compile(r"^(.*?)\s+Level\s+(\d+)\b")
_SLOT_ID = re.compile(r"build\.php\?id=(\d+)")
_CONSTRUCT = re.compile(r"dorf2\.php\?a=(\d+)&(?:amp;)?id=(\d+)&(?:amp;)?c=\w+")
_UNIT_CLASS = re.compile(r"\bu(\d+)\b")
_NEWDID = re.compile(r"newdid=(\d+)")


def _soup(html):
    return BeautifulSoup(html, "html.parser")


def _ints(text):
    return [int(n) for n in re.findall(r"-?\d+", text)]


def duration_seconds(text):
    """'1:04:20' -> 3860. Returns None if it doesn't look like a duration."""
    parts = text.strip().split(":")
    if len(parts) != 3 or not all(p.strip().isdigit() for p in parts):
        return None
    h, m, s = (int(p) for p in parts)
    return h * 3600 + m * 60 + s


def is_login_page(html):
    return 'name="ft" value="a4"' in html


def is_prestart_page(html):
    """The login page before the world opens (COMMENCE / START_TIME not reached): a message or a countdown
    where the login form would be. Logging in cannot work until it goes away."""
    return 'class="og-card og-login"' in html and not is_login_page(html)


def parse_task_claims(html):
    """Rewards ready on tasks.php: [(claim key, checker)] in page order - tasks ('12') and chests ('chest10')."""
    out = []
    for form in _soup(html).select("form.tzt-claim"):
        key, chk = form.find("input", attrs={"name": "claim"}), form.find("input", attrs={"name": "c"})
        if key and key.get("value") and chk is not None:
            out.append((key["value"], chk.get("value", "")))
    return out


def parse_task_result(html):
    """What a claim paid, as the page tells the player: the one-line message, or the reveal popup's
    title and reward chips (chests and item rewards). '' when the page shows neither."""
    soup = _soup(html)
    msg = soup.select_one("p.tzt-msg")
    if msg:
        return msg.get_text(" ", strip=True)
    box = soup.select_one(".tzt-reveal")
    if box:
        title = box.find("h2")
        chips = [c.get_text(" ", strip=True) for c in box.select(".tzt-chip")]
        return ((title.get_text(" ", strip=True) + ": ") if title else "") + ", ".join(c for c in chips if c)
    return ""


def parse_resources(soup):
    """Stock, capacity and hourly production from the resource bar (present on every page)."""
    out = {}
    for kind, cell_id in _RES_CELL.items():
        # old resource bar: <td id="l4">; redesigned cards: <span id="l4" class="tz-rraw">
        cell = soup.find(id=cell_id) or soup.select_one(".tz-r-%s .tz-rraw" % kind)
        if cell is None:
            raise ValueError(f"resource cell {cell_id} not found")
        amount, cap = cell.get_text(strip=True).split("/")
        # title holds production per hour; for crop it is already net of upkeep
        out[kind] = {"amount": int(amount), "cap": int(cap), "prod": int(float(cell.get("title", "0")))}
    return out


def parse_gold(soup):
    """Village gold from the gold card: {"amount", "cap", "prod"} or None when gold is off."""
    cell = soup.select_one(".tz-r-gold .tz-rraw")
    if cell is None:
        return None
    nums = re.findall(r"\d+(?:\.\d+)?", cell.get_text(strip=True))
    if len(nums) < 2:
        return None
    return {"amount": int(float(nums[0])), "cap": int(float(nums[1])), "prod": float(cell.get("title", "0") or 0)}


_FINISH_PRICE = re.compile(r"for\s+(\d+)\s+gold", re.I)


def parse_queue(soup):
    """Build queue from the 'building_contract' table (dorf1/dorf2).

    A job that is building now and can be paid for has a "Finish now" link (finish_href, finish_price).
    """
    table = soup.find("table", id="building_contract")
    if table is None:
        return []
    queue = []
    for row in table.find_all("tr"):
        link = row.find("a", href=_SLOT_ID)
        timer = row.find("span", id=re.compile(r"^timer\d+$"))
        if link is None or timer is None:
            continue
        # old queue: "(Level 12)"; redesigned queue: "-> Level 12"
        level = re.search(r"Level\s+(\d+)", row.get_text(" ", strip=True))
        finish = row.find("a", class_="tz-job-finish")
        price = _FINISH_PRICE.search(finish.get("onclick", "") or finish.get("title", "")) if finish else None
        queue.append({
            "slot": int(_SLOT_ID.search(link["href"]).group(1)),
            "name": canon(link.get_text(strip=True)),
            "to_level": int(level.group(1)) if level else None,
            "seconds_left": duration_seconds(timer.get_text()) or 0,
            "finish_href": finish["href"].replace("&amp;", "&") if finish else None,
            "finish_price": int(price.group(1)) if price else None,
        })
    return queue


def parse_troops(soup):
    """Troops currently in the village (own + reinforcements), as {unit_id: count}."""
    table = soup.find("table", id="troops")
    troops = {}
    if table is None:
        return troops
    for row in table.find_all("tr"):
        img = row.find("img", class_="unit")
        num = row.find("td", class_="num")
        if img is None or num is None:
            continue
        m = _UNIT_CLASS.search(" ".join(img.get("class", [])))
        if m:
            troops[int(m.group(1))] = int(num.get_text(strip=True) or 0)
    return troops


def parse_incoming(soup):
    """Incoming attacks from the movements table: {"attacks": n, "first_in": seconds or None}."""
    out = {"attacks": 0, "first_in": None}
    table = soup.find("table", id="movements")
    if table is None:
        return out
    for row in table.find_all("tr"):
        img = row.find("img", class_="att1")
        if img is None:
            continue
        nums = _ints(row.find("div", class_="mov").get_text(" ", strip=True)) if row.find("div", class_="mov") else []
        timer = row.find("span", id=re.compile(r"^timer\d+$"))
        out["attacks"] += nums[0] if nums else 1
        secs = duration_seconds(timer.get_text()) if timer else None
        if secs is not None and (out["first_in"] is None or secs < out["first_in"]):
            out["first_in"] = secs
    return out


def parse_villages(soup):
    """Village list (only shown when the account has more than one village)."""
    table = soup.find("table", id="vlist")
    villages = []
    if table is None:
        return villages
    for row in table.find_all("tr"):
        link = row.find("a", href=_NEWDID)
        if link is None:
            continue
        coords = _ints(row.find("td", class_="aligned_coords").get_text(" ", strip=True)) \
            if row.find("td", class_="aligned_coords") else []
        villages.append({
            "id": int(_NEWDID.search(link["href"]).group(1)),
            "name": link.get_text(strip=True),
            "x": coords[0] if len(coords) > 1 else None,
            "y": coords[1] if len(coords) > 1 else None,
            "current": "hl" in (row.find("td", class_="dot") or {}).get("class", []),
        })
    return villages


def _areas(soup):
    """Map slot id -> area title for the village/field maps (deduplicated)."""
    areas = {}
    for area in soup.find_all("area", href=_SLOT_ID):
        slot = int(_SLOT_ID.search(area["href"]).group(1))
        areas.setdefault(slot, area.get("title", "").strip())
    # redesigned field map: one <a class="fm-field" title="Woodcutter Level 3"> per field
    for link in soup.find_all("a", class_="fm-field", href=_SLOT_ID):
        slot = int(_SLOT_ID.search(link["href"]).group(1))
        areas.setdefault(slot, link.get("title", "").strip())
    return areas


def parse_dorf1(html):
    soup = _soup(html)
    fields = []
    for slot, title in sorted(_areas(soup).items()):
        if slot not in FIELD_SLOTS:
            continue
        m = _LEVEL_TITLE.match(title)
        if not m or canon(m.group(1)) not in FIELD_KIND:
            continue
        fields.append({"slot": slot, "kind": FIELD_KIND[canon(m.group(1))], "level": int(m.group(2))})
    return {"resources": parse_resources(soup), "fields": fields, "queue": parse_queue(soup),
            "troops": parse_troops(soup), "incoming": parse_incoming(soup),
            "villages": parse_villages(soup), "gold": parse_gold(soup)}


def parse_dorf2(html):
    """Village centre: slot -> {"name", "level"} for buildings, None for empty sites."""
    soup = _soup(html)
    buildings = {}
    for slot, title in _areas(soup).items():
        if not 19 <= slot <= 44:   # 41-44: the four extra building slots
            continue
        m = _LEVEL_TITLE.match(title)
        buildings[slot] = {"name": canon(m.group(1)), "level": int(m.group(2))} if m else None
    return {"buildings": buildings, "queue": parse_queue(soup)}


def parse_build_page(html):
    """build.php?id=N for an existing field/building: upgrade link (if allowed now) and cost.

    Levels that also cost village gold (above level 10, the Treasury, storage 21-25) show a fifth
    number after the four resources: it becomes cost["gold"]."""
    soup = _soup(html)
    contract = soup.find("p", id="contract")
    result = {"href": None, "cost": None, "duration": None, "status": None}
    if contract is None:
        return result
    nums = [int(s.get_text(strip=True)) for s in contract.find_all("span", class_="little_res")]
    if len(nums) in (4, 5):
        result["cost"] = dict(zip(RESOURCES, nums[:4]))
        if len(nums) == 5:
            result["cost"]["gold"] = nums[4]
    m = re.search(r"\d+:\d{2}:\d{2}", contract.get_text(" ", strip=True))
    if m:
        result["duration"] = duration_seconds(m.group(0))
    link = contract.find("a", class_="build")
    if link is not None:
        result["href"] = link["href"].replace("&amp;", "&")
    status = contract.find("span", class_="none")
    if status is not None:
        result["status"] = status.get_text(" ", strip=True)
    return result


def parse_construct_page(html):
    """build.php?id=N for an empty site: building name -> {"href" or None, "cost" or None}.

    href is only present when the game would let us build it right now.
    """
    soup = _soup(html)
    options = {}
    for h2 in soup.find_all("h2"):
        name = canon(h2.get_text(strip=True))
        entry = {"href": None, "cost": None}
        for el in h2.find_all_next():
            if el.name == "h2":
                break
            if el.name == "td" and "res" in el.get("class", []) and entry["cost"] is None:
                parts = [p for p in el.get_text(" ", strip=True).split("|")]
                nums = [_ints(p) for p in parts[:4]]
                if len(nums) == 4 and all(n for n in nums):
                    entry["cost"] = dict(zip(RESOURCES, (n[0] for n in nums)))
            href = el.get("href") if el.name == "a" else None
            if href and _CONSTRUCT.search(href) and entry["href"] is None:
                entry["href"] = href.replace("&amp;", "&")
        # the game can list a building twice (built-now entry, then again under "soon" without a
        # link): keep the entry we can act on, or the later one hides it (the Bakery never got built)
        if name not in options or (entry["href"] and not options[name]["href"]):
            options[name] = entry
    return options


def parse_train_page(html):
    """Barracks/Residence page: trainable units and what is in training.

    Returns {"form": bool, "units": {uid: {"cost", "max", "available"}}, "training": {uid: count}}.
    Elite units (heavy cavalry, siege, chiefs, settlers) also cost village gold: the cost line shows a
    coin (svg.tz-coin-sm) followed by the gold per unit, which becomes cost["gold"].
    """
    soup = _soup(html)
    form = soup.find("form", attrs={"name": "snd"})
    out = {"form": form is not None, "units": {}, "training": {}}
    if form is not None:
        for row in form.find_all("tr"):
            inp = row.find("input", attrs={"name": re.compile(r"^t\d+$")})
            img = row.find("img", class_="unit")
            if inp is None or img is None:
                continue
            uid = int(inp["name"][1:])
            details = row.find("div", class_="details")
            nums = _ints(details.get_text(" ", strip=True).split(":")[0]) if details else []
            info = row.find("span", class_="info")
            maxcell = row.find("td", class_="max")
            cost = dict(zip(RESOURCES, nums[:4])) if len(nums) >= 4 else None
            coin = details.find("svg", class_="tz-coin-sm") if details else None
            if cost is not None and coin is not None:
                g = _ints(str(coin.next_sibling or ""))
                if g:
                    cost["gold"] = g[0]
            out["units"][uid] = {
                "cost": cost,
                "available": (_ints(info.get_text()) or [0])[0] if info else 0,
                "max": (_ints(maxcell.get_text()) or [0])[0] if maxcell else 0,
            }
    progress = soup.find("table", class_="under_progress")
    if progress is not None:
        for row in progress.find_all("tr"):
            img = row.find("img", class_="unit")
            desc = row.find("td", class_="desc")
            if img is None or desc is None:
                continue
            m = _UNIT_CLASS.search(" ".join(img.get("class", [])))
            n = _ints(desc.get_text(" ", strip=True))
            if m and n:
                uid = int(m.group(1))
                out["training"][uid] = out["training"].get(uid, 0) + n[0]
    return out


def parse_research_link(html, unit_id):
    """Academy page: the research link for `unit_id` (offered only when it can start now), or None."""
    for a in _soup(html).find_all("a", class_="research"):
        href = (a.get("href") or "").replace("&amp;", "&")
        if re.search(r"[?&]a=%d(?:&|$)" % unit_id, href):
            return href
    return None


def parse_map_center(html):
    """(x, y) the map page is centred on (the current village when opened without params)."""
    soup = _soup(html)
    xp = soup.find("input", attrs={"name": "xp"})
    yp = soup.find("input", attrs={"name": "yp"})
    if xp is None or yp is None:
        return None
    return int(xp["value"]), int(yp["value"])


def parse_tile(html):
    """karte.php?d=..&c=.. tile view: {"free": bool, "fields": [wood, clay, iron, crop] or None, "gold_mines": n}.

    A free valley shows a "Land distribution" table: one row per resource (icon img.r1..r4) and, since
    2026-11-05, an extra Gold Mine row on valleys that have them. Rows are read by their icon, not by count.
    """
    soup = _soup(html)
    dist = soup.find("table", id="distribution")
    if dist is None:
        return {"free": False, "fields": None, "gold_mines": 0}
    fields, gold = {}, 0
    for tr in dist.select("tbody tr"):
        val = tr.select_one("td.val")
        if val is None:
            continue
        try:
            n = int(val.get_text(strip=True))
        except ValueError:
            continue
        img = tr.select_one("td.ico img")
        cls = " ".join(img.get("class", [])) if img else ""
        m = re.search(r"\br([1-4])\b", cls)
        if m:
            fields[int(m.group(1))] = n
        elif "gold" in tr.get_text(" ", strip=True).lower() or tr.select_one("svg.tz-coin-sm"):
            gold = n
    if len(fields) != 4:
        return {"free": False, "fields": None, "gold_mines": 0}
    return {"free": True, "fields": [fields[i] for i in (1, 2, 3, 4)], "gold_mines": gold}


def parse_culture_points(html):
    """(have, needed for the next village) from the culture points card, or None."""
    soup = _soup(html)
    box = soup.find(class_="tz-cp-num")
    if box is None:
        return None
    nums = _ints(box.get_text(" ", strip=True).replace(",", ""))
    return (nums[0], nums[1]) if len(nums) >= 2 else None


def parse_own_uid(html):
    """Own player id from the header's Profile link, or None."""
    for a in _soup(html).find_all("a", href=re.compile(r"spieler\.php\?uid=\d+")):
        if a.get_text(strip=True).lower() == "profile":
            return int(re.search(r"uid=(\d+)", a["href"]).group(1))
    return None


def parse_profile_villages(html):
    """Village ids (wref) in a profile page's village list, in page order."""
    soup = _soup(html)
    links = [a for div in soup.select("div.tz-prof-vname") for a in div.find_all("a", href=re.compile(r"karte\.php\?d=\d+"))]
    if not links:
        table = soup.find("table", id="villages")
        links = table.find_all("a", href=re.compile(r"karte\.php\?d=\d+")) if table else []
    out = []
    for a in links:
        wref = int(re.search(r"d=(\d+)", a["href"]).group(1))
        if wref not in out:
            out.append(wref)
    return out


def parse_capital(html):
    """Village id (wref) of the capital from a profile page's village list, or None."""
    soup = _soup(html)
    for div in soup.select("div.tz-prof-vname"):   # redesigned profile: a "Capital" tag next to the village link
        if any(t.get_text(strip=True).lower() == "capital" for t in div.select("span.tz-ally-role")):
            link = div.find("a", href=re.compile(r"karte\.php\?d=\d+"))
            if link:
                return int(re.search(r"d=(\d+)", link["href"]).group(1))
    table = soup.find("table", id="villages")
    if table is None:
        return None
    for td in table.find_all("td", class_="nam"):
        if "(Capital)" in td.get_text(" ", strip=True):
            link = td.find("a", href=re.compile(r"karte\.php\?d=\d+"))
            if link:
                return int(re.search(r"d=(\d+)", link["href"]).group(1))
    return None


def parse_market(html):
    """Marketplace send page: free/total merchants, carry per merchant, villages with merchants on the way.

    Returns {"merchants": n, "total": n, "carry": n, "sending_to": set(wref)} or None if there is no send form.
    """
    soup = _soup(html)
    if soup.find("input", attrs={"name": "ft", "value": "check"}) is None:
        return None
    mer = soup.find("td", class_="mer")
    nums = _ints(mer.get_text(" ", strip=True).replace(",", "")) if mer else []
    carry = nums[2] if len(nums) >= 3 else 0   # redesigned page: "Trade carts 20 of 20 free 10,000 each"
    for p in ([] if carry else soup.find_all("p")):
        if "carry" in p.get_text(" ", strip=True).lower() and p.find("b"):
            carry = (_ints(p.find("b").get_text()) or [0])[0]
            break
    sending = set()
    for h4 in soup.find_all("h4"):
        if "on the way" not in h4.get_text(" ", strip=True).lower():  # "Own merchants on the way"
            continue
        for el in h4.find_all_next():
            if el.name == "h4":
                break
            if el.name == "a" and re.search(r"karte\.php\?d=(\d+)", el.get("href", "")):
                sending.add(int(re.search(r"d=(\d+)", el["href"]).group(1)))
    return {"merchants": nums[0] if nums else 0, "total": nums[1] if len(nums) > 1 else 0,
            "carry": carry, "sending_to": sending}


def parse_send_confirm(html):
    """The confirm step of a resource shipment: form fields of the ft=mk1 form, or None if refused."""
    soup = _soup(html)
    for form in soup.find_all("form"):
        if form.find("input", attrs={"name": "ft", "value": "mk1"}) is None:
            continue
        data = {}
        for inp in form.find_all("input"):
            name = inp.get("name")
            if not name or inp.get("type") == "image":
                continue
            data[name] = inp.get("value", "")
        data["s1"] = "ok"
        return data
    return None


def parse_a2b_confirm(html):
    """The confirm step of a troop order (a2b.php): form fields of the a=533374 form, or None if refused."""
    soup = _soup(html)
    for form in soup.find_all("form"):
        if form.find("input", attrs={"name": "a", "value": "533374"}) is None:
            continue
        data = {}
        for inp in form.find_all("input"):
            name = inp.get("name")
            if not name or inp.get("type") == "image":
                continue
            if inp.get("type") == "radio" and not inp.has_attr("checked"):
                continue
            data[name] = inp.get("value", "")
        data["s1"] = "ok"
        return data
    return None


_KARTE_D = re.compile(r"karte\.php\?d=(\d+)")
_SEND_BACK_R = re.compile(r"a2b\.php\?r=(\d+)")


def parse_stationed(html):
    """Troops of the current village stationed in other villages: the Rally Point's "Troops in other village"
    cards (Templates/Build/16.tpl; not the oasis cards, whose first link is the player).
    [{"id": enforcement id (a2b.php?r=<id> sends them back), "at": wref of the village they defend,
      "units": {unit id: n}}] - the champion is not in "units"."""
    out = []
    for card in _soup(html).find_all("div", class_="tz-tcard"):
        btn = card.find("a", href=_SEND_BACK_R)
        sub = card.find("span", class_="tz-tcard-sub")
        first = sub.find("a") if sub else None
        if not btn or not first or not _KARTE_D.search(first.get("href", "")):
            continue
        units = {}
        for tile in card.find_all("span", class_="tz-tu"):
            img, b = tile.find("img"), tile.find("b")
            m = _UNIT_CLASS.search(" ".join(img.get("class", []))) if img else None
            if m and b:
                units[int(m.group(1))] = int(re.sub(r"\D", "", b.get_text()) or 0)
        out.append({"id": int(_SEND_BACK_R.search(btn["href"]).group(1)),
                    "at": int(_KARTE_D.search(first["href"]).group(1)), "units": units})
    return out


def parse_embassy(html):
    """Embassy page: {"alliance": name or None, "invites": [{"alliance", "accept_href"}]}."""
    soup = _soup(html)
    out = {"alliance": None, "invites": []}
    info = soup.find("table", id="ally_info")
    if info is not None:
        rows = info.find_all("tr")
        for row in rows:
            th, td = row.find("th"), row.find("td")
            if th and td and th.get_text(strip=True).lower().startswith("name"):
                err = td.find("span", class_="error")
                if err:
                    err.extract()
                out["alliance"] = td.get_text(" ", strip=True)
        if out["alliance"] is None:
            out["alliance"] = "?"
        return out
    join = soup.find("table", id="join")
    if join is not None:
        for row in join.find_all("tr"):
            nam, acc = row.find("td", class_="nam"), row.find("td", class_="acc")
            if nam and acc and acc.find("a"):
                out["invites"].append({"alliance": nam.get_text(" ", strip=True),
                                       "accept_href": acc.find("a")["href"].replace("&amp;", "&")})
    return out


def parse_alliance_members(html):
    """Player names in the alliance overview's member list (empty if not in an alliance). The redesigned page
    lists div.tz-ally-member blocks (name link in .tz-ally-mname); the original one a table#member with td.pla."""
    soup = _soup(html)
    names = [a.get_text(strip=True) for a in soup.select("div.tz-ally-member .tz-ally-mname a[href*='spieler.php']")]
    if names:
        return names
    table = soup.find("table", id="member")
    if table is None:
        return []
    return [td.get_text(strip=True) for td in table.find_all("td", class_="pla")]


def parse_alliance_member_ids(html):
    """{player name: uid} from the alliance overview's member list (same two layouts as parse_alliance_members)."""
    soup = _soup(html)
    links = soup.select("div.tz-ally-member .tz-ally-mname a[href*='spieler.php']")
    if not links:
        table = soup.find("table", id="member")
        links = [td.find("a") for td in table.find_all("td", class_="pla")] if table is not None else []
    out = {}
    for a in links:
        m = re.search(r"uid=(\d+)", a.get("href", "")) if a is not None else None
        if m:
            out[a.get_text(strip=True)] = int(m.group(1))
    return out


def parse_alliance_rights(html):
    """The option numbers this member may use, from the alliance options page (allianz.php?s=5): one button per
    right held, e.g. 4 = invite a player, 1 = positions and rights. The game refuses the rest without an error."""
    out = set()
    for b in _soup(html).select("button[name='o']"):
        try:
            out.add(int(b.get("value", "")))
        except ValueError:
            pass
    return out


def parse_form_error(html):
    """The first non-empty error text on a page (e.g. an invitation that was refused), or None."""
    for el in _soup(html).select("p.error, span.error"):
        text = el.get_text(" ", strip=True)
        if text:
            return text
    return None


def has_found_form(html):
    """True if a2b.php?id=..&s=1 shows the 'found new village' form (settlers ready, tile free)."""
    soup = _soup(html)
    return soup.find("input", attrs={"name": "a", "value": "new"}) is not None


# --- raiding (travbot/raid.py) -------------------------------------------------

def parse_map_block(text):
    """ajax.php?f=k7 (17x17 map block, JSON) -> list of tiles:
    {"x", "y", "wref", "oasis": bool, "village": name or None, "owner", "pop", "alliance", "tribe"}.
    Unoccupied oases have no owner; occupied ones have owner and pop "-"."""
    import json
    out = []
    for col in json.loads(text):
        for t in col:
            if len(t) < 5:
                continue
            m = re.search(r"d=(\d+)", str(t[4]))
            tile = {"x": int(t[0]), "y": int(t[1]), "wref": int(m.group(1)) if m else None,
                    "oasis": int(t[3] or 0) > 0, "village": None, "owner": None, "pop": None,
                    "alliance": None, "tribe": None}
            if len(t) >= 12:
                pop = str(t[9]).strip()
                tile.update(village=t[7] or None, owner=t[8] or None,
                            pop=int(pop) if pop.isdigit() else None,
                            alliance=t[10] or None, tribe=int(t[11]) if str(t[11]).isdigit() else None)
            out.append(tile)
    return out


def parse_oasis_animals(html):
    """karte.php tile view of an unoccupied oasis: number of animals in it (0 = empty), or None."""
    table = _soup(html).find("table", id="troop_info")
    if table is None:
        return None
    return sum((_ints(td.get_text()) or [0])[0] for td in table.select("td.val"))


def parse_report_list(html):
    """berichte.php: [{"id", "topic"}] of the reports on the page, newest first."""
    out = []
    for a in _soup(html).find_all("a", href=re.compile(r"berichte\.php\?id=\d+")):
        out.append({"id": int(re.search(r"id=(\d+)", a["href"]).group(1)), "topic": a.get_text(" ", strip=True)})
    return out


def _report_rows(table):
    """unit ids, troops row and casualties row of a report's attacker/defender table."""
    ids = [int(_UNIT_CLASS.search(" ".join(img.get("class", []))).group(1))
           for img in table.select("tbody.units img.unit") if _UNIT_CLASS.search(" ".join(img.get("class", [])))]
    rows = {}
    for tr in table.select("tbody.units tr"):
        th = tr.find("th")
        if th is None:
            continue
        # the row's own cells only: the game's report (Templates/Notice/1.tpl) does not close the Troops row
        # before the Casualties row, so html.parser nests one in the other and a deep search counted every
        # defender twice when all of them fell (2026-12-18: 1,625 defenders read as 3,250)
        cells = [td.get_text(strip=True) for td in tr.find_all("td", recursive=False)]
        rows[th.get_text(strip=True).lower()] = cells
    def row(*names):
        for n in names:
            for k, v in rows.items():
                if k.startswith(n):
                    return v
        return []
    return ids, row("troops"), row("casualties")


def parse_report(html):
    """One attack/raid/scout report (berichte.php?id=..), from the attacker's side:
    {"target": wref or None, "sent": {uid: n}, "dead": {uid: n}, "loot": int, "carry": int,
     "defenders": int or None (None = unknown, e.g. every attacker died)}."""
    soup = _soup(html)
    att = soup.find("table", id="attacker")
    if att is None:
        return None
    ids, troops, dead = _report_rows(att)
    num = lambda s: int(s) if s.isdigit() else 0
    out = {"target": None, "sent": {}, "dead": {}, "loot": 0, "carry": 0, "defenders": 0}
    for i, uid in enumerate(ids):
        if i < len(troops) and num(troops[i]):
            out["sent"][uid] = num(troops[i])
        if i < len(dead) and num(dead[i]):
            out["dead"][uid] = num(dead[i])
    carry = soup.select_one("tbody.goods div.carry")
    if carry is not None:
        nums = _ints(carry.get_text())
        if len(nums) >= 2:
            out["loot"], out["carry"] = nums[0], nums[1]
    unknown = False
    for d in soup.find_all("table", class_="defender"):
        head = d.find("thead")
        link = head.find("a", href=re.compile(r"karte\.php\?d=\d+")) if head else None
        if link is not None and out["target"] is None:
            out["target"] = int(re.search(r"d=(\d+)", link["href"]).group(1))
        _, dtroops, _ = _report_rows(d)
        if any(c == "?" for c in dtroops):
            unknown = True
        out["defenders"] += sum(num(c) for c in dtroops)
    if unknown:
        out["defenders"] = None
    return out


# --- army, intel and requests (plan 2026-11-13-smarter-bots) ----------------------------------

def parse_report_detail(html):
    """parse_report() plus who attacked and what the defenders had, for reports of attacks ON the bot and for
    scouting results: {"attacker_uid", "attacker_wref", "def_troops": {uid: n} (None if hidden),
    "info": text of the scout information row or ""} merged into parse_report()'s dict."""
    base = parse_report(html)
    if base is None:
        return None
    soup = _soup(html)
    att = soup.find("table", id="attacker")
    head = att.find("thead") if att else None
    uid = head.find("a", href=re.compile(r"spieler\.php\?uid=\d+")) if head else None
    vil = head.find("a", href=re.compile(r"karte\.php\?d=\d+")) if head else None
    base["attacker_uid"] = int(re.search(r"uid=(\d+)", uid["href"]).group(1)) if uid else None
    base["attacker_wref"] = int(re.search(r"d=(\d+)", vil["href"]).group(1)) if vil else None
    troops, hidden, fallen = {}, False, 0
    for d in soup.find_all("table", class_="defender"):
        ids, dtroops, ddead = _report_rows(d)
        fallen += sum(int(c) for c in ddead if c.isdigit())
        for i, u in enumerate(ids):
            if i < len(dtroops):
                if dtroops[i] == "?":
                    hidden = True
                elif dtroops[i].isdigit() and int(dtroops[i]):
                    troops[u] = troops.get(u, 0) + int(dtroops[i])
    base["def_troops"] = None if hidden else troops
    base["def_dead"] = None if hidden else fallen   # defenders that fell, all kinds together
    info = ""
    for th in soup.select("tbody.goods th"):
        if th.get_text(strip=True).lower().startswith("information"):
            td = th.find_next_sibling("td")
            info = td.get_text(" ", strip=True) if td else ""
    base["info"] = info
    return base


def parse_travel_time(html):
    """a2b confirmation page: travel time in seconds ("in H:MM:SS"), or None."""
    el = _soup(html).select_one("tbody.infos div.in")
    if el is None:
        return None
    m = re.search(r"(\d+):(\d{2}):(\d{2})", el.get_text())
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) if m else None


def parse_champion_option(html):
    """a2b send form: the value of the first champion that can go along (select name=champ), or None."""
    sel = _soup(html).find("select", attrs={"name": "champ"})
    if sel is None:
        return None
    for opt in sel.find_all("option"):
        v = (opt.get("value") or "").strip()
        if v and v != "0":
            return v
    return None


def parse_upgrades(html):
    """Blacksmith/Armoury page: {unit_id: {"level": n (incl. queued), "href": upgrade link or None}}."""
    out = {}
    for tr in _soup(html).find_all("tr"):
        img = tr.find("img", class_="unit")
        if img is None:
            continue
        m = _UNIT_CLASS.search(" ".join(img.get("class", [])))
        if not m:
            continue
        lv = re.search(r"\(\s*\w+\s+(\d+)(?:\+(\d+))?\s*\)", tr.get_text(" ", strip=True))
        a = tr.find("a", class_="research")
        href = (a.get("href") or "").replace("&amp;", "&") if a else None
        out[int(m.group(1))] = {"level": (int(lv.group(1)) + int(lv.group(2) or 0)) if lv else 0,
                                "href": href if href and "build.php" in href else None}
    return out


def parse_celebration_running(html):
    """Town Hall page: True if a celebration is under way in this village."""
    return _soup(html).select_one("div.tz-fest-card.is-on") is not None


def parse_oasis_troops(html):
    """karte.php tile view of an unoccupied oasis: {animal unit id: count} ({} = empty), or None."""
    table = _soup(html).find("table", id="troop_info")
    if table is None:
        return None
    out = {}
    for tr in table.find_all("tr"):
        img, val = tr.find("img", class_="unit"), tr.find("td", class_="val")
        m = _UNIT_CLASS.search(" ".join(img.get("class", []))) if img else None
        n = _ints(val.get_text()) if val else []
        if m and n and n[0] > 0:
            out[int(m.group(1))] = n[0]
    return out


_BONUS_KIND = {"lumber": "wood", "wood": "wood", "clay": "clay", "iron": "iron", "crop": "crop"}


def parse_bonuses(html):
    """Town Center production bonuses (capital only): {"left": {kind: seconds left, 0 = off}, "ids": {kind: plus.php
    id}}. None on another village (the page points to the capital) or without the table."""
    soup = _soup(html)
    table = soup.find("table", class_="tz-mbplus-table")
    if table is None or soup.find("div", class_="tz-mbplus-away") is not None:
        return None
    out = {"left": {}, "ids": {}}
    for tr in table.find_all("tr"):
        f, s = tr.find("td", class_="tz-f"), tr.find("td", class_="tz-s")
        if f is None or s is None:
            continue
        kind = next((v for k, v in _BONUS_KIND.items() if k in f.get_text(" ", strip=True).lower()), None)
        if kind is None:
            continue
        text, left = s.get_text(" ", strip=True).lower(), 0
        if "active" in text and "inactive" not in text:
            for n, unit in re.findall(r"(\d+)\s*([dhm])", text):
                left += int(n) * {"d": 86400, "h": 3600, "m": 60}[unit]
            left = max(left, 60)
        out["left"][kind] = left
        a = tr.find("a", href=re.compile(r"plus\.php\?id=\d+"))
        if a:
            out["ids"][kind] = int(re.search(r"id=(\d+)", a["href"]).group(1))
    return out if out["left"] else None


def parse_npc(html):
    """Marketplace NPC trade form: {"m1": [wood, clay, iron, crop] as the page shows them} or None (no form)."""
    soup = _soup(html)
    form = soup.find("form", attrs={"name": "snd"})
    if form is None or form.find("input", attrs={"name": "ft", "value": "mk3"}) is None:
        return None
    m1 = [int(float(i.get("value") or 0)) for i in form.find_all("input", attrs={"name": "m1[]"})]
    return {"m1": m1} if len(m1) == 4 else None
