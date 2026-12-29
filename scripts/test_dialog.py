"""Проверка всех веток диалога без отправки в Telegram: docker compose run --rm -T --no-deps bot python scripts/test_dialog.py
(файл копируется в контейнер через stdin: ... bot python - < scripts/test_dialog.py)."""
import time

from askue import config, db
from askue.dialog import Router

cfg = config.load()
conn = db.connect()
r = Router(cfg)
d = r.dialogs["k28"]
ALL = d.all_mask
one = 1 << 3          # Склад 2
two = (1 << 0) | (1 << 3)
ids = [o["id"] for o in d.objs]
tot = 1 << ids.index("total")
sub = (1 << ids.index("sklad3")) | (1 << ids.index("servis777"))
codes = ["m", "S", "C", "P:0", "Pt:0:3", "Pa:0", "Pd:%d" % one,
         "Pp:%d:now" % one, "Pp:%d:now" % ALL, "Pp:%d:15" % one, "Pp:%d:180" % one, "Pp:%d:720" % two, "Pp:%d:1440" % ALL,
         "E:0", "Ed:%d" % two, "Ep:%d:today" % two, "Ep:%d:today" % (ALL | tot), "Ep:%d:yday" % one, "Ep:%d:mon" % tot,
         "Ep:%d:pmon" % one, "Ep:%d:cust" % one,
         "Ev:%d:today:c" % (ALL | tot), "Ev:%d:today:b" % (ALL | tot), "Ev:%d:7d:b" % two, "Ev:%d:mon:c" % one,
         "chart:3", "now", "energy", "I", "home", "Subs", "Subt:m9", "Subt:m9", "Sub", "m", "k28~m", "R",
         "Pp:%d:now" % sub, "Pp:%d:180" % sub, "Ep:%d:today" % sub, "Ev:%d:today:b" % (sub | ALL | tot), "Ev:%d:today:c" % sub,
         "W", "Wp:today", "Wp:yday", "Wp:7d", "Wp:mon", "Wp:pmon", "Wp:cust"]
codes += ["m9~" + c for c in (
    "m", "S", "C", "R", "P:0", "Pt:0:0", "Pa:0", "Pd:3", "Pp:3:now", "Pp:1:now", "Pp:3:15", "Pp:3:180", "Pp:3:1440", "Pp:2:180",
    "E:0", "Ed:3", "Ep:3:today", "Ep:1:today", "Ep:3:pmon", "Ev:3:today:c", "Ev:3:today:b", "Ev:2:7d:b", "W", "Wp:today", "Wp:yday")]
bad = 0
for c in codes:
    t0 = time.time()
    try:
        v = r.handle(conn, 1, c, True)
        kbl = max((len(b["callback_data"]) for row in v.kb.get("inline_keyboard", []) for b in row), default=0)
        info = ("png %d КБ" % (len(v.png) // 1024)) if v.kind == "photo" else ("текст %d симв." % len(v.text))
        print("OK  %-22s %-5s %-14s cb<=%d  %.1f с | %s" % (c, v.kind, info, kbl, time.time() - t0,
                                                         v.text.replace("\n", " / ")[:110]))
        if kbl > 64:
            bad += 1
            print("   !!! callback_data длиннее 64 байт")
    except Exception as e:  # noqa: BLE001
        bad += 1
        print("ERR %-22s %s: %s" % (c, type(e).__name__, e))
# свой период: ввод ждём только от той площадки, где нажата кнопка
for code, text in (("k28~Wp:cust", "24.11–26.11"), ("k28~Ep:%d:cust" % one, "20.11–23.11"), ("k28~Ep:%d:cust" % one, "чепуха"),
                   ("m9~Ep:3:cust", "29.12–30.12")):
    r.handle(conn, 1, code, True)
    v = r.custom_period(conn, 1, text)
    want = code.split("~")[0] + "~"
    ok = v is not None and all(b["callback_data"].startswith(want) for row in v.kb["inline_keyboard"] for b in row)
    bad += not ok
    print("OK " if ok else "ERR", code, text, "|", v and v.text.replace("\n", " / ")[:140])
r.handle(conn, 1, "m9~Ep:3:cust", True)
r.handle(conn, 1, "home", True)
if r.custom_period(conn, 1, "24.11–26.11") is not None:
    bad += 1
    print("ERR ввод периода остался после ухода на другой экран")
print("ошибок:", bad)
