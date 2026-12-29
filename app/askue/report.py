"""Тексты для Telegram по объектам (Склад 1, Склад 2 расчётом, Склад 3, ...) и по точкам (техника)."""
import datetime as dt
import statistics
from zoneinfo import ZoneInfo

from .config import objects as cfg_objects
from .query import object_kwh

SPARK = "▁▂▃▄▅▆▇█"


def _q(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _fmt(x, nd=1, unit=""):
    """Число с запятой и единицей; «нет данных», если значения нет."""
    if x is None:
        return "нет данных"
    s = (("%." + str(nd) + "f") % x).replace(".", ",")
    return s + (" " + unit if unit else "")


def tariff(cfg):
    return cfg.get("reports", {}).get("tariff_rub_per_kwh")


def kwh_rub(x, cfg, nd=1):
    """«123,4 кВт·ч (1 049 ₽)» — энергия и её стоимость по тарифу из config.yaml."""
    s = _fmt(x, nd, "кВт·ч")
    t = tariff(cfg)
    if x is None or not t:
        return s
    return "%s (%s ₽)" % (s, "{:,.0f}".format(x * t).replace(",", " "))


def tariff_note(cfg):
    t = tariff(cfg)
    return "Рубли — по тарифу %s ₽ за кВт·ч." % _fmt(t, 2).rstrip("0").rstrip(",") if t else None


# ---------- данные по объектам ----------
def now_power(conn, cfg):
    """Мощность «сейчас» по объектам: среднее за now_avg_s по 2-секундным данным, кВт. Плюс время последних данных."""
    sec = int(cfg["reports"].get("now_avg_s", 10))
    rows = _q(conn, """SELECT object_id, avg(p), max(ts) FROM object_power_fast
                       WHERE ts > now() - make_interval(secs => %s) GROUP BY object_id""", (sec,))
    if not rows:  # быстрых данных нет — берём последние минутные
        rows = _q(conn, """SELECT object_id, avg(p), max(ts) FROM object_power_1m
                           WHERE ts > now() - interval '3 minutes' GROUP BY object_id""")
    ids = {o["id"] for o in cfg["objects"]}
    return {r[0]: (r[1], r[2]) for r in rows if r[0] in ids}


def avg_power(conn, minutes):
    rows = _q(conn, """SELECT object_id, avg(p) FROM object_power_1m
                       WHERE ts > now() - make_interval(mins => %s) GROUP BY object_id""", (minutes,))
    return {r[0]: r[1] for r in rows}


def typical_night(conn, cfg):
    """Медиана часовых средних мощностей в ночные часы за прошлые дни, кВт."""
    rep = cfg["reports"]
    h1, h2 = rep["night_hours"]
    tz = cfg["timezone"]
    rows = _q(conn, """
        SELECT object_id, percentile_cont(0.5) WITHIN GROUP (ORDER BY hp) FROM (
            SELECT object_id, date_trunc('hour', ts) AS hh, avg(p) AS hp FROM object_power_1m
            WHERE ts > now() - make_interval(days => %s)
              AND extract(hour FROM ts AT TIME ZONE %s) >= %s AND extract(hour FROM ts AT TIME ZONE %s) < %s
            GROUP BY object_id, hh) x
        GROUP BY object_id""", (rep["typical_days"], tz, h1, tz, h2))
    return {r[0]: r[1] for r in rows}


def energy_day(conn, day):
    """{object_id: (кВт·ч, время первых данных за этот день)}"""
    return {r[0]: (r[1], r[2]) for r in _q(conn, "SELECT object_id, kwh, t_first FROM object_energy_day WHERE day = %s", (day,))}


def spark_series(conn, minutes=120, buckets=24):
    """{объект: [средняя мощность по интервалам, от старых к новым]} за minutes минут (None — нет данных)."""
    step = max(1, minutes // buckets)
    rows = _q(conn, """
        SELECT object_id, floor(extract(epoch FROM now() - ts) / 60 / %s)::int AS b, avg(p)
        FROM object_power_1m WHERE ts > now() - make_interval(mins => %s)
        GROUP BY 1, 2""", (step, minutes))
    data = {}
    for oid, b, p in rows:
        data.setdefault(oid, {})[b] = p
    return {oid: [d.get(b) for b in range(buckets - 1, -1, -1)] for oid, d in data.items()}


def sparklines(conn, minutes=120, buckets=24):
    """Мини-тренд за minutes минут из символов ▁▂▃▄▅▆▇█ (шкала своя у каждого объекта, от 0 до максимума)."""
    out = {}
    for oid, series in spark_series(conn, minutes, buckets).items():
        top = max([v for v in series if v is not None] + [0.1])
        out[oid] = "".join(" " if v is None else SPARK[min(7, int(v / top * 7.999))] for v in series)
    return out


def assess(o, now_kw, night_kw, rep):
    """Оценка объекта: (значок, пояснение)."""
    thr = o.get("night_max_kw")
    if now_kw is None:
        return "⚪", "Нет данных."
    if thr is not None:
        if now_kw > thr:
            return "🔴", "Выше порога %s — не выключен?" % _fmt(thr, 1, "кВт")
        return "🟢", "В норме (порог %s)." % _fmt(thr, 1, "кВт")
    if night_kw is not None and now_kw > max(night_kw * rep["suspicious_factor"], rep["suspicious_min_kw"]):
        return "🟠", "Больше обычного ночного — проверить."
    if night_kw is None:
        return "⚪", "Порог не задан, статистики пока нет."
    return "🟢", "Как обычно ночью."


# ---------- отчёты ----------
def _label(o, bold=True):
    """Имя объекта для текста; нитка склада — с отступом под своим складом."""
    if o.get("parent"):
        return "   ↳ " + o["name"]  # Склад 3/1 — под строкой «Склад 3»
    return "<b>%s</b>" % o["name"] if bold else o["name"]


def _head(cfg, title):
    now = dt.datetime.now(ZoneInfo(cfg["timezone"]))
    return ["<b>%s — %s</b>" % (title, now.strftime("%d.%m.%Y %H:%M")), cfg["site"], ""]


def evening_report(conn, cfg, title="Вечерний отчёт", full=True):
    """full=False — для охраны: только объекты, которые требуют проверки."""
    tz = ZoneInfo(cfg["timezone"])
    today = dt.datetime.now(tz).date()
    midnight = dt.datetime.combine(today, dt.time(0), tz)
    cur = avg_power(conn, 5)  # за 5 минут: короткие пуски не дают ложных тревог
    night = typical_night(conn, cfg)
    energy = energy_day(conn, today)
    lines = _head(cfg, title)
    flagged, unknown, objs = [], 0, cfg_objects(cfg, with_total=False)
    for o in objs:
        now_kw = cur.get(o["id"])
        icon, note = assess(o, now_kw, night.get(o["id"]), cfg["reports"])
        kwh, since = energy.get(o["id"], (None, None))
        period = "с %s" % since.astimezone(tz).strftime("%H:%M") if since and since - midnight > dt.timedelta(minutes=15) else "за сегодня"
        line = "%s %s: сейчас %s, обычно ночью %s, %s %s. %s" % (
            icon, _label(o), _fmt(now_kw, 1, "кВт"), _fmt(night.get(o["id"]), 1, "кВт"), period, kwh_rub(kwh, cfg, 0), note)
        if icon in ("🔴", "🟠"):
            flagged.append(line)
        elif icon == "⚪":
            unknown += 1
        if full:
            lines.append(line)
    if not full:
        if flagged:
            lines += flagged
        else:
            lines.pop()  # без пустой строки перед итогом
    if full:
        tot = [o for o in cfg["objects"] if o.get("total")]
        for o in tot:
            kwh, _ = energy.get(o["id"], (None, None))
            lines.append("")
            lines.append("<b>%s</b>: сейчас %s, за сегодня %s." % (o["name"], _fmt(cur.get(o["id"]), 1, "кВт"), kwh_rub(kwh, cfg, 0)))
    lines.append("")
    if flagged:
        lines.append("Требуют проверки: %d." % len(flagged))
    elif unknown == len(objs):
        lines.append("Оценить пока нельзя: ночные пороги не заданы, а статистика ночного потребления "
                     "накопится примерно за неделю.")
    elif unknown:
        lines.append("Объекты, которые можно оценить, в норме. Без оценки: %d." % unknown)
    else:
        lines.append("Все объекты в норме.")
    if full and tariff_note(cfg):
        lines.append(tariff_note(cfg))
    return "\n".join(lines)


def now_report(conn, cfg):
    """«Сейчас»: мощность каждого объекта (среднее за несколько секунд) и мини-тренд за 2 часа."""
    tz = ZoneInfo(cfg["timezone"])
    cur = now_power(conn, cfg)
    night = typical_night(conn, cfg)
    spark = sparklines(conn)
    lines = _head(cfg, "Сейчас")
    for o in cfg["objects"]:
        kw, ts = cur.get(o["id"], (None, None))
        if o.get("total"):
            lines.append("")
            lines.append("<b>%s</b>: %s" % (o["name"], _fmt(kw, 1, "кВт")))
            lines.append("<code>%s</code>" % spark.get(o["id"], ""))
            continue
        icon, _ = assess(o, kw, night.get(o["id"]), cfg["reports"])
        lines.append("%s %s: %s" % (icon, _label(o), _fmt(kw, 1, "кВт")))
        lines.append("<code>%s</code>" % spark.get(o["id"], ""))
    newest = max([v[1] for v in cur.values() if v[1]], default=None)
    lines.append("")
    lines.append("Мощность — среднее за %s с; тренд — последние 2 часа, шкала у каждого объекта своя. Данные на %s." % (
        cfg["reports"].get("now_avg_s", 10), newest.astimezone(tz).strftime("%H:%M:%S") if newest else "—"))
    return "\n".join(lines)


def morning_report(conn, cfg):
    """Расход за прошлые сутки по объектам и сравнение с медианой предыдущих 7 суток."""
    tz = ZoneInfo(cfg["timezone"])
    y = dt.datetime.now(tz).date() - dt.timedelta(days=1)
    rows = _q(conn, "SELECT day, object_id, kwh FROM object_energy_day WHERE day BETWEEN %s AND %s",
              (y - dt.timedelta(days=7), y))
    by = {}
    for day, oid, kwh in rows:
        by.setdefault(oid, {})[day] = kwh
    lines = _head(cfg, "Утренняя сводка за %s" % y.strftime("%d.%m.%Y"))
    for o in cfg["objects"]:
        d = by.get(o["id"], {})
        prev = [v for k, v in d.items() if k != y and v is not None]
        cmp = ""
        if prev and d.get(y) is not None:
            med = statistics.median(prev)
            if med > 0.5:
                cmp = ", обычно %s, %+.0f%%" % (_fmt(med, 0, "кВт·ч"), (d[y] - med) / med * 100)
        name = "<b>%s</b>" % o["name"] if o.get("total") else _label(o, bold=False)
        lines.append("%s: %s%s" % (name, kwh_rub(d.get(y), cfg, 0), cmp))
    lines.append("")
    lines += work_split_lines(conn, cfg, y)
    lines.append("")
    # месяц того дня, за который сводка (1-го числа — весь прошлый месяц), по конец этого дня
    m0 = dt.datetime.combine(y.replace(day=1), dt.time(0), tz)
    lines.append(period_energy_text(conn, cfg, m0, dt.datetime.combine(y, dt.time(0), tz) + dt.timedelta(days=1),
                                    "С начала месяца"))
    if tariff_note(cfg):
        lines.append(tariff_note(cfg))
    return "\n".join(lines)


MONTHS = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь",
          "ноябрь", "декабрь"]
WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def _n(x):
    """Целое с пробелом между тысячами; «—», если значения нет."""
    return "—" if x is None else "{:,.0f}".format(x).replace(",", " ")


def _e(x, cfg):
    """кВт·ч для таблиц: целое, а на небольших площадках (kwh_decimals) меньше 100 — с десятыми."""
    return _fmt(x, 1) if x is not None and cfg.get("kwh_decimals") and abs(x) < 100 else _n(x)


def morning_summary(conn, cfg):
    """Утренняя сводка одной таблицей-картинкой: прошлые сутки и месяц этих суток (рабочее / нерабочее, ₽).
    Возвращает (png, подпись)."""
    from . import charts, worktime  # worktime сам импортирует report
    tz = ZoneInfo(cfg["timezone"])
    y = dt.datetime.now(tz).date() - dt.timedelta(days=1)
    a = dt.datetime.combine(y, dt.time(0), tz)
    b = a + dt.timedelta(days=1)
    m0 = dt.datetime.combine(y.replace(day=1), dt.time(0), tz)
    t = tariff(cfg) or 0
    h1, h2 = cfg["reports"].get("work_time", ["08:00", "19:00"])
    prev = {}
    for day, oid, kwh in _q(conn, "SELECT day, object_id, kwh FROM object_energy_day WHERE day >= %s AND day < %s",
                            (y - dt.timedelta(days=7), y)):
        if kwh is not None:
            prev.setdefault(oid, []).append(kwh)
    ed, _, t0d, _, _ = worktime.split(conn, cfg, a, b)
    em, _, t0m, t1m, missing = worktime.split(conn, cfg, m0, b)
    off, _ = worktime.off_days(cfg, y, y)
    kind = ("выходной" if y.weekday() >= 5 else "праздник") if off else "рабочий день"

    def row(o, e, last):
        w, f = e.get(o["id"], {}).get("work", 0.0), e.get(o["id"], {}).get("off", 0.0)
        s = w + f
        cells = [o.get("short") or o["name"], _e(s, cfg), _n(s * t) if t else "—", _e(w, cfg),
                 "%s · %d%%" % (_e(f, cfg), round(f / s * 100)) if s > 0.5 else _e(f, cfg), last(o, s)]
        return (None if o.get("total") else o.get("color"), cells, bool(o.get("total")))

    def vs_usual(o, s):
        p = prev.get(o["id"])
        if not p or t0d is None:
            return ""
        med = statistics.median(p)
        return "%+.0f%%" % ((s - med) / med * 100) if med > 0.5 else ""

    days_m = (t1m - t0m).total_seconds() / 86400 if t0m else 0

    def per_day(o, s):
        return _e(s / days_m, cfg) if days_m >= 0.5 else ""

    head = ["Объект", "кВт·ч", "₽", "рабочее", "нерабочее", ""]
    blocks = []
    if t0d is not None:
        blocks.append(("%s, %s — %s" % (y.strftime("%d.%m.%Y"), WEEKDAYS[y.weekday()], kind),
                       head[:5] + ["к обычн."], [row(o, ed, vs_usual) for o in cfg["objects"]]))
    if t0m is not None:
        since = " (данные с %s)" % t0m.astimezone(tz).strftime("%d.%m %H:%M") if t0m - m0 > dt.timedelta(hours=1) else ""
        blocks.append(("%s %d, %02d–%02d.%02d%s" % (MONTHS[y.month - 1].capitalize(), y.year, 1, y.day, y.month, since),
                       head[:5] + ["в сутки"], [row(o, em, per_day) for o in cfg["objects"]]))
    if not blocks:
        return None, "Утренняя сводка за %s: данных нет." % y.strftime("%d.%m.%Y")
    footer = ["Рабочее — будни по производственному календарю РФ %s–%s." % (h1, h2),
              "Нерабочее — %s–%s, выходные и праздники (кВт·ч · доля от суммы)." % (h2, h1),
              ("₽ — по тарифу %s ₽/кВт·ч. " % _fmt(t, 2).rstrip("0").rstrip(",") if t else "")
              + "«к обычн.» — к медиане 7 прошлых суток; «в сутки» — среднее за сутки."]
    if missing:
        footer.append("Внимание: для %s г. праздники в календаре не заданы." % ", ".join(map(str, missing)))
    png = charts.table_png("Утренняя сводка — %s" % cfg["site"].split(", ", 1)[-1], blocks, footer,
                           [3.1, 1.25, 1.35, 1.35, 1.9, 1.35])
    tot = next((o for o in cfg["objects"] if o.get("total")), None)
    cap = "Утренняя сводка, %s, за %s." % (cfg["site_name"], y.strftime("%d.%m.%Y"))
    if tot:
        for label, e, ok in (("за сутки", ed, t0d), (MONTHS[y.month - 1] + " с 1-го", em, t0m)):
            if ok is not None:
                v = e.get(tot["id"], {})
                s = v.get("work", 0) + v.get("off", 0)
                cap += " %s %s: %s кВт·ч (%s ₽)." % (tot["name"], label, _n(s), _n(s * t))
    return png, cap


STATUS = {"🔴": ("выше порога", "#c62828"), "🟠": ("проверить", "#e65100"), "🟢": ("норма", "#2e7d32"),
          "⚪": ("нет оценки", "#888888")}


def evening_summary(conn, cfg, title="Вечерний отчёт", full=True):
    """Вечерний отчёт одной таблицей-картинкой: мощность сейчас, обычная ночная, расход за сегодня, оценка.
    Возвращает (png, подпись)."""
    from . import charts
    tz = ZoneInfo(cfg["timezone"])
    now = dt.datetime.now(tz)
    today = now.date()
    midnight = dt.datetime.combine(today, dt.time(0), tz)
    cur = avg_power(conn, 5)  # за 5 минут: короткие пуски не дают ложных тревог
    night = typical_night(conn, cfg)
    energy = energy_day(conn, today)
    t = tariff(cfg) or 0
    rep = cfg["reports"]
    rows, flagged, unknown, late = [], [], 0, []
    objs = cfg_objects(cfg, with_total=False)
    for o in objs:
        now_kw, nk = cur.get(o["id"]), night.get(o["id"])
        icon, _ = assess(o, now_kw, nk, rep)
        kwh, since = energy.get(o["id"], (None, None))
        mark = ""
        if since and since - midnight > dt.timedelta(minutes=15):
            mark = "*"
            late.append("%s — с %s" % (o.get("short") or o["name"], since.astimezone(tz).strftime("%H:%M")))
        label, color = STATUS[icon]
        if icon in ("🔴", "🟠"):
            flagged.append("%s (сейчас %s)" % (o["name"], _fmt(now_kw, 1, "кВт")))
        elif icon == "⚪":
            unknown += 1
        cells = [o.get("short") or o["name"], _fmt(now_kw, 1) if now_kw is not None else "—",
                 _fmt(nk, 1) if nk is not None else "—", _e(kwh, cfg) + mark,
                 _n(kwh * t) if t and kwh is not None else "—", (label, color)]
        rows.append((o.get("color"), cells if full else cells[:3] + cells[5:], False))
    for o in cfg["objects"]:
        if o.get("total"):
            kwh, _ = energy.get(o["id"], (None, None))
            kw = cur.get(o["id"])
            cells = [o["name"], _fmt(kw, 1) if kw is not None else "—", "", _e(kwh, cfg),
                     _n(kwh * t) if t and kwh is not None else "—", ""]
            rows.append((None, cells if full else cells[:3] + cells[5:], True))
    if flagged:
        verdict = "Требуют проверки: %s." % ", ".join(flagged)
    elif unknown == len(objs):
        verdict = "Оценить пока нельзя: нет порогов и статистики ночного потребления."
    elif unknown:
        verdict = "Объекты, которые можно оценить, в норме. Без оценки: %d." % unknown
    else:
        verdict = "Все объекты в норме."
    h1, h2 = rep["night_hours"]
    footer = ["«Сейчас» — средняя мощность за последние 5 минут, кВт.",
              "«Обычно ночью» — медиана часовых средних %02d:00–%02d:00 за %s прошлых суток, кВт." % (
                  h1, h2, rep["typical_days"]),
              "«Проверить» — сейчас больше обычной ночной в %s раза и больше %s." % (
                  _fmt(rep["suspicious_factor"], 1).replace(",0", ""), _fmt(rep["suspicious_min_kw"], 1, "кВт").replace(",0", ""))]
    thr = ["%s %s" % (o.get("short") or o["name"], _fmt(o["night_max_kw"], 1, "кВт").replace(",0", ""))
           for o in objs if o.get("night_max_kw") is not None]
    if thr:
        footer.append("«Выше порога» — больше заданного ночного порога: " + ", ".join(thr) + ".")
    if late and full:
        footer.append("* Расход не с полуночи: " + "; ".join(late) + ".")
    if t and full:
        footer.append("₽ — по тарифу %s ₽/кВт·ч." % _fmt(t, 2).rstrip("0").rstrip(","))
    sub = "Сегодня, %s, %s — на %s" % (today.strftime("%d.%m.%Y"), WEEKDAYS[today.weekday()], now.strftime("%H:%M"))
    head = ["Объект", "сейчас", "обычно ночью", "за сегодня, кВт·ч", "₽", "оценка"]
    widths = [2.9, 1.15, 1.6, 1.95, 1.2, 1.6]
    if not full:
        head, widths = head[:3] + head[5:], [3.4, 1.6, 2.2, 2.2]
    png = charts.table_png("%s — %s" % (title, cfg["site"].split(", ", 1)[-1]), [(sub, head, rows)], footer, widths)
    tot = next((o for o in cfg["objects"] if o.get("total")), None)
    cap = "%s, %s, %s. %s" % (title, cfg["site_name"], now.strftime("%d.%m.%Y %H:%M"), verdict)
    if full and tot and energy.get(tot["id"], (None,))[0] is not None:
        k = energy[tot["id"]][0]
        cap += " %s за сегодня: %s кВт·ч (%s ₽)." % (tot["name"], _e(k, cfg), _n(k * t))
    return png, cap


def now_summary(conn, cfg):
    """«Сводка сейчас» таблицей: мощность (среднее за несколько секунд), обычная ночная, оценка, тренд за 2 часа."""
    from . import charts
    tz = ZoneInfo(cfg["timezone"])
    cur = now_power(conn, cfg)
    night = typical_night(conn, cfg)
    spark = spark_series(conn, 120, 40)
    rows, flagged = [], []
    for o in cfg["objects"]:
        kw, _ = cur.get(o["id"], (None, None))
        sp = {"spark": spark.get(o["id"]), "color": o.get("color") or "#555555"}
        if o.get("total"):
            rows.append((None, [o["name"], _fmt(kw, 1) if kw is not None else "—", "", "", sp], True))
            continue
        icon, _ = assess(o, kw, night.get(o["id"]), cfg["reports"])
        label, color = STATUS[icon]
        if icon in ("🔴", "🟠"):
            flagged.append(o["name"])
        nk = night.get(o["id"])
        rows.append((o.get("color"), [o.get("short") or o["name"], _fmt(kw, 1) if kw is not None else "—",
                                      _fmt(nk, 1) if nk is not None else "—", (label, color), sp], False))
    newest = max([v[1] for v in cur.values() if v[1]], default=None)
    at = newest.astimezone(tz).strftime("%H:%M:%S") if newest else "—"
    rep = cfg["reports"]
    h1, h2 = rep["night_hours"]
    footer = ["«Сейчас» — средняя мощность за %s с, кВт; «обычно ночью» — медиана %02d:00–%02d:00 за %s суток, кВт."
              % (rep.get("now_avg_s", 10), h1, h2, rep["typical_days"]),
              "Тренд — последние 2 часа, шкала у каждой строки своя (от 0 до максимума за 2 часа)."]
    png = charts.table_png("Сводка сейчас — %s" % cfg["site"].split(", ", 1)[-1],
                           [("Данные на %s" % at, ["Объект", "сейчас", "обычно ночью", "оценка", "тренд 2 ч"], rows)],
                           footer, [2.9, 1.15, 1.6, 1.6, 2.6])
    tot = next((o for o in cfg["objects"] if o.get("total")), None)
    cap = "Сводка сейчас, %s, %s." % (cfg["site_name"], at)
    if tot and cur.get(tot["id"], (None,))[0] is not None:
        cap += " %s: %s." % (tot["name"], _fmt(cur[tot["id"]][0], 1, "кВт"))
    cap += (" Обратить внимание: %s." % ", ".join(flagged)) if flagged else ""
    return png, cap


def status_summary(conn, cfg):
    """«Связь» таблицей: по каждому каналу счётчиков — последние данные, задержка, рост энергии отдачи за час."""
    from . import charts
    tz = ZoneInfo(cfg["timezone"])
    seen = {r[0]: r[1] for r in _q(conn, "SELECT point, max(ts) FROM power_fast WHERE ts > now() - interval '1 day' GROUP BY point")}
    full = {r[0]: r[1] for r in _q(conn, "SELECT point, max(ts) FROM readings GROUP BY point")}
    exp = export_growth(conn, 60)
    now = dt.datetime.now(dt.timezone.utc)
    lim = cfg["alerts"]["offline_min"]
    exp_lim = cfg["alerts"]["export_kwh_per_hour"]
    rows, bad = [], []
    for p in cfg["points"]:
        if p.get("retired"):
            continue
        t = seen.get(p["id"]) or full.get(p["id"])
        e = exp.get(p["id"], 0) or 0
        if t is None:
            state, lag = ("нет данных", "#888888"), "—"
        else:
            sec = (now - t).total_seconds()
            lag = "%d с" % sec if sec < 120 else ("%d мин" % (sec // 60) if sec < 7200 else "%d ч" % (sec // 3600))
            if sec > lim * 60:
                state = ("нет связи", "#c62828")
            elif e > exp_lim:
                state = ("проверить ТТ", "#e65100")
            else:
                state = ("норма", "#2e7d32")
        if state[0] != "норма":
            bad.append("%s — %s" % (p["name"], state[0]))
        lt = t.astimezone(tz) if t else None
        when = "—" if lt is None else lt.strftime("%H:%M:%S" if lt.date() == dt.datetime.now(tz).date() else "%d.%m %H:%M")
        rows.append((None, [p.get("short") or p["name"], when, lag, _fmt(e, 2), state], False))
    footer = ["«Нет связи» — данных от канала нет дольше %d мин." % lim,
              "«Проверить ТТ» — энергия отдачи выросла за час больше чем на %s;" % _fmt(exp_lim, 2, "кВт·ч"),
              "у потребителя её быть не должно, похоже на перевёрнутый трансформатор тока."]
    png = charts.table_png("Связь со счётчиками — %s" % cfg["site"].split(", ", 1)[-1],
                           [("На %s" % dt.datetime.now(tz).strftime("%d.%m.%Y %H:%M:%S"),
                             ["Канал счётчика", "данные", "задержка", "отдача/ч, кВт·ч", "состояние"], rows)],
                           footer, [4.0, 1.4, 1.2, 1.9, 1.8])
    cap = "Связь со счётчиками, %s: " % cfg["site_name"] + ("; ".join(bad) + "." if bad else "все каналы в норме.")
    return png, cap


def work_split_lines(conn, cfg, day):
    """Строки утренней сводки: энергия за сутки day в рабочее и нерабочее время по каждому объекту."""
    from . import worktime  # worktime сам импортирует report
    tz = ZoneInfo(cfg["timezone"])
    h1, h2 = cfg["reports"].get("work_time", ["08:00", "19:00"])
    a = dt.datetime.combine(day, dt.time(0), tz)
    energy, _, t0, _, missing = worktime.split(conn, cfg, a, a + dt.timedelta(days=1))
    if t0 is None:
        return ["<b>Рабочее / нерабочее время</b>: данных нет."]
    off, _ = worktime.off_days(cfg, day, day)
    if off:
        return ["<b>Рабочее / нерабочее время</b>: %s — %s по производственному календарю, весь расход нерабочий." % (
            day.strftime("%d.%m"), "выходной" if day.weekday() >= 5 else "праздничный день")]
    lines = ["<b>Рабочее (%s–%s) / нерабочее время</b>, ☀️ / 🌙:" % (h1, h2)]
    for o in cfg["objects"]:
        e = energy.get(o["id"], {"work": 0.0, "off": 0.0})
        s = e["work"] + e["off"]
        share = ", нерабочее %d %%" % round(e["off"] / s * 100) if s > 0.05 else ""
        name = "<b>%s</b>" % o["name"] if o.get("total") else _label(o, bold=False)
        lines.append("%s: ☀️ %s · 🌙 %s%s" % (name, kwh_rub(e["work"], cfg, 0), kwh_rub(e["off"], cfg, 0), share))
    if missing:
        lines.append("⚠️ Для %s г. праздники в календаре не заданы." % ", ".join(map(str, missing)))
    return lines


def month_start(cfg, months_back=0):
    tz = ZoneInfo(cfg["timezone"])
    d = dt.datetime.now(tz).date().replace(day=1)
    for _ in range(months_back):
        d = (d - dt.timedelta(days=1)).replace(day=1)
    return dt.datetime.combine(d, dt.time(0), tz)


def period_energy(conn, cfg, start, end=None):
    """Энергия за период по показаниям счётчиков энергии (как у энергосбыта): по точкам — показания
    на начало и конец периода; по объектам — разность с учётом знаков. Возвращает (points, objects, t0, t1)."""
    end_sql = "AND ts < %s" if end else ""
    params = (start,) + ((end,) if end else ())
    pts = _q(conn, """
        SELECT p.id, p.name, a.e0, b.e1, a.t0, b.t1 FROM points p
        LEFT JOIN LATERAL (SELECT e_import AS e0, ts AS t0 FROM readings r
                           WHERE r.point = p.id AND ts >= %%s %s ORDER BY ts LIMIT 1) a ON true
        LEFT JOIN LATERAL (SELECT e_import AS e1, ts AS t1 FROM readings r
                           WHERE r.point = p.id AND ts >= %%s %s ORDER BY ts DESC LIMIT 1) b ON true
        WHERE p.site = %%s ORDER BY p.sort""" % (end_sql, end_sql), params + params + (cfg["site_id"],))
    rows = _q(conn, "SELECT id, name, is_total FROM objects WHERE site = %s ORDER BY sort", (cfg["site_id"],))
    kwh = object_kwh(conn, [r[0] for r in rows], start, end)  # с учётом смены состава объектов во времени
    objs = [(oid, name, is_total, kwh.get(oid)) for oid, name, is_total in rows]
    t0 = min([r[4] for r in pts if r[4]], default=None)
    t1 = max([r[5] for r in pts if r[5]], default=None)
    return pts, objs, t0, t1


def period_energy_text(conn, cfg, start, end, title):
    tz = ZoneInfo(cfg["timezone"])
    pts, objs, t0, t1 = period_energy(conn, cfg, start, end)
    if t0 is None:
        return "%s: данных нет." % title
    lines = ["<b>%s</b>: данные с %s по %s" % (title, t0.astimezone(tz).strftime("%d.%m %H:%M"), t1.astimezone(tz).strftime("%d.%m %H:%M"))]
    for oid, name, is_total, kwh in objs:
        lines.append(("<b>%s</b>: %s" if is_total else "%s: %s") % (name, kwh_rub(kwh, cfg)))
    return "\n".join(lines)


def energy_report(conn, cfg):
    """Расход за текущий и прошлый месяц + показания счётчиков энергии — для сверки с энергосбытом."""
    tz = ZoneInfo(cfg["timezone"])
    cur, prev = month_start(cfg), month_start(cfg, 1)
    lines = _head(cfg, "Расход энергии")
    lines.append(period_energy_text(conn, cfg, cur, None, "Текущий месяц"))
    lines.append("")
    lines.append(period_energy_text(conn, cfg, prev, cur, "Прошлый месяц"))
    pts, _, _, _ = period_energy(conn, cfg, cur, None)
    lines.append("")
    lines.append("<b>Показания счётчиков энергии (приём), кВт·ч</b>")
    for pid, name, e0, e1, t0, t1 in pts:
        lines.append("%s: %s → %s" % (name, _fmt(e0, 1), _fmt(e1, 1)))
    lines.append("")
    lines.append("Для сверки с энергосбытом сравнивайте «%s» с коммерческим счётчиком за те же даты. "
                 "Данные собираются с %s." % (next(o["name"] for o in cfg["objects"] if o.get("total")), cfg["data_since"]))
    if tariff_note(cfg):
        lines.append(tariff_note(cfg))
    return "\n".join(lines)


def status_report(conn, cfg):
    """Техника: связь по каждому каналу счётчиков и рост энергии отдачи."""
    tz = ZoneInfo(cfg["timezone"])
    seen = {r[0]: r[1] for r in _q(conn, "SELECT point, max(ts) FROM power_fast WHERE ts > now() - interval '1 day' GROUP BY point")}
    full = {r[0]: r[1] for r in _q(conn, "SELECT point, max(ts) FROM readings GROUP BY point")}
    exp = export_growth(conn, 60)
    now = dt.datetime.now(dt.timezone.utc)
    lim = cfg["alerts"]["offline_min"]
    lines = ["<b>Связь со счётчиками</b>"]
    for p in cfg["points"]:
        if p.get("retired"):
            continue
        t = seen.get(p["id"]) or full.get(p["id"])
        if t is None:
            lines.append("⚪ %s: данных нет" % p["name"])
            continue
        icon = "🟢" if (now - t).total_seconds() <= lim * 60 else "🔴"
        extra = ""
        if exp.get(p["id"], 0) > cfg["alerts"]["export_kwh_per_hour"]:
            icon, extra = "🟠", ", растёт энергия отдачи (+%s за час) — проверить ТТ" % _fmt(exp[p["id"]], 2, "кВт·ч")
        lines.append("%s %s: %s%s" % (icon, p["name"], t.astimezone(tz).strftime("%d.%m %H:%M:%S"), extra))
    return "\n".join(lines)


def export_growth(conn, minutes):
    rows = _q(conn, """SELECT point, max(e_export) - min(e_export) FROM readings
                       WHERE ts > now() - make_interval(mins => %s) GROUP BY point""", (minutes,))
    return {r[0]: r[1] or 0 for r in rows}


def last_seen(conn):
    rows = _q(conn, """SELECT point, max(ts) FROM (
                           SELECT point, ts FROM power_fast WHERE ts > now() - interval '1 day'
                           UNION ALL SELECT point, max(ts) FROM readings GROUP BY point) x GROUP BY point""")
    return {r[0]: r[1] for r in rows}
