"""Valley page parsing: the 4 resource rows by icon, with and without the Gold Mine row (bug 2026-12-05:
the gold row made every free valley look occupied, so no bot ever found a place to settle)."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from travbot import parse

ROW = '<tr><td class="ico"><img class="r{i}" src="img/x.gif"></td><td class="val">{n}</td><td class="desc">x</td></tr>'
GOLD = ('<tr><td class="ico"><svg class="tz-coin-sm" viewBox="0 0 24 24"></svg></td>'
        '<td class="val">{n}</td><td class="desc">Gold Mine</td></tr>')

def page(vals, gold=None):
    rows = "".join(ROW.format(i=i + 1, n=n) for i, n in enumerate(vals)) + (GOLD.format(n=gold) if gold else "")
    return ('<html><body><table id="distribution" class="tableNone"><thead><tr><th colspan="3">Land distribution'
            '</th></tr></thead><tbody>' + rows + '</tbody></table></body></html>')

r = parse.parse_tile(page([4, 4, 4, 6], gold=2))
assert r == {"free": True, "fields": [4, 4, 4, 6], "gold_mines": 2}, r
r = parse.parse_tile(page([3, 3, 3, 9]))
assert r == {"free": True, "fields": [3, 3, 3, 9], "gold_mines": 0}, r
r = parse.parse_tile('<html><body><table id="village_info"></table></body></html>')
assert r["free"] is False and r["fields"] is None, r
r = parse.parse_tile(page([4, 4, 4]))
assert r["free"] is False, r
print("tile_test OK")
