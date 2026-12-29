"""Пошаговый диалог в Telegram: площадка (Кардачинская 28 / 9 Мая) → Мощность и Энергия — объект(ы) → период → ответ с кнопками уточнения.

Состояние хранится прямо в callback_data (до 64 байт), объекты кодируются битовой маской
по порядку objects в config.yaml. Экраны возвращаются как View; бот сам решает, править сообщение или
прислать новое (текст нельзя превратить в картинку правкой).

Router — выбор площадки и общие экраны, Dialog — экраны одной площадки (cfg из config.for_site).
Общие коды: home — выбор площадки; Subs, Subt:<площадка> — подписки на вечерний отчёт; I — о системе.
Коды площадки в кнопках идут с её id: «m9~P:3» (без id — старые сообщения, это первая площадка):
  m                      меню площадки
  R                      отчёт по запросу (таблица вечернего отчёта)
  S / C                  сводка сейчас / связь со счётчиками
  P:<mask>               мощность: выбор объектов;  Pt:<mask>:<i> — отметить i;  Pa:<mask> — все объекты
  Pd:<mask>              мощность: выбор периода
  Pp:<mask>:<период>     мощность: ответ (период: now | 15 | 180 | 720 | 1440 минут)
  E:<mask>, Et, Ea, Ed   энергия: то же для объектов и периода
  Ep:<mask>:<код>        энергия: итог числом (код: today | yday | 7d | mon | pmon | cYYYYMMDD-YYYYMMDD | cust)
  Ev:<mask>:<код>:<вид>  энергия: график (вид: c — нарастающим, b — по часам/дням)
  W, Wp:<код>            рабочее / нерабочее время: выбор периода и отчёт по всем объектам (коды как у Ep)
"""
import datetime as dt
import logging
import re
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from . import charts, query, report, worktime
from . import config as config_mod
from .report import _e, _fmt, _n, kwh_rub, tariff, tariff_note

log = logging.getLogger("askue.dialog")

POWER_PERIODS = [("now", "Сейчас"), ("15", "15 мин"), ("180", "3 ч"), ("720", "12 ч"), ("1440", "24 ч")]
ENERGY_PERIODS = [("today", "Сегодня"), ("yday", "Вчера"), ("7d", "7 дней"),
                  ("mon", "Этот месяц"), ("pmon", "Прошлый месяц"), ("cust", "Свой период")]
PERIOD_RE = re.compile(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?\s*[-–—]\s*(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?")


@dataclass
class View:
    kind: str                      # "text" | "photo"
    text: str = ""                 # текст или подпись к картинке
    png: bytes = b""
    kb: dict = field(default_factory=dict)


def btn(text, data):
    return {"text": text, "callback_data": data}


def menu_kb(admin, many):
    rows = [[btn("⚡ Мощность", "P:0"), btn("🔋 Энергия", "E:0")] if admin else [btn("⚡ Мощность", "P:0")],
            *([[btn("🌗 Рабочее / нерабочее время", "W")]] if admin else []),
            [btn("🟢 Сводка сейчас", "S")] + ([btn("🔌 Связь", "C")] if admin else []),
            [btn("⇄ Другой объект" if many else "◀ Начало", "home")]]
    return {"inline_keyboard": rows}


def is_subscribed(conn, chat_id, site):
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM subscribers WHERE chat_id = %s AND site = %s", (str(chat_id), site))
        return cur.fetchone() is not None


def subscribers(conn, site):
    with conn.cursor() as cur:
        cur.execute("SELECT chat_id FROM subscribers WHERE site = %s ORDER BY since", (site,))
        return [r[0] for r in cur.fetchall()]


def toggle_subscription(conn, chat_id, site, title=""):
    """Подписать/отписать чат на отчёты площадки. Возвращает True, если теперь подписан."""
    if is_subscribed(conn, chat_id, site):
        conn.execute("DELETE FROM subscribers WHERE chat_id = %s AND site = %s", (str(chat_id), site))
        return False
    conn.execute("INSERT INTO subscribers (chat_id, title, site) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                 (str(chat_id), title, site))
    return True


def info_text(cfg):
    """Краткая справка о системе — закрепляется в чате и показывается по кнопке «О системе»."""
    lines = []
    for s in cfg["sites"]:
        names = [o["name"] for o in cfg["objects"] if o["site"] == s["id"] and not o.get("total") and not o.get("parent")]
        lines.append("%s <b>%s</b>: %s." % (s.get("icon", ""), s["name"], ", ".join(names)))
    first = cfg["sites"][0]["name"]
    return ("<b>ℹ️ АСКУЭ — учёт электроэнергии</b>\n"
            "Мощность и расход энергии по объектам. Объекты между собой не связаны, отчёты у каждого свои.\n\n"
            "%s\n\n"
            "📊 <b>Полная панель отчётности</b> (%s): %s\n"
            "Открывается только из локальной сети базы и офиса: графики, история, ночное потребление, "
            "сверка с энергосбытом.\n\n"
            "🤖 <b>В боте</b>: /menu → объект → ⚡ Мощность или 🔋 Энергия → что показать → период.\n"
            "Мощность обновляется каждые 2 с. Вечерний отчёт — %s, утренняя сводка — %s."
            % ("\n".join(lines), first, cfg.get("dashboard_url", ""),
               cfg["reports"]["evening_time"], cfg["reports"].get("morning_time", "08:00")))


# Кнопки площадки несут её id: «m9~P:3». Эти коды общие, без площадки:
GLOBAL = ("home", "Subs", "Subt:", "I")


def with_site(kb, sid):
    """Дописать площадку ко всем кнопкам клавиатуры, кроме общих и уже подписанных."""
    return {"inline_keyboard": [[b if "~" in b["callback_data"] or b["callback_data"].startswith(GLOBAL)
                                 else btn(b["text"], sid + "~" + b["callback_data"]) for b in row]
                                for row in kb.get("inline_keyboard", [])]}


def home_kb(sid=None):
    kb = {"inline_keyboard": [[btn("🏠 Меню", "m")]]}
    return with_site(kb, sid) if sid else kb


class Router:
    """Начальный экран (выбор площадки), подписки и справка; остальное — диалог выбранной площадки."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.sites = cfg["sites"]
        self.dialogs = {s["id"]: Dialog(config_mod.for_site(cfg, s["id"])) for s in self.sites}

    def label(self, s):
        return ("%s %s" % (s.get("icon", ""), s["name"])).strip()

    def home(self, conn):
        lines = ["<b>АСКУЭ</b>", "Какой объект?", ""]
        for s in self.sites:
            c = self.dialogs[s["id"]].cfg
            tot = config_mod.main_total(c)
            now = query.power_now(conn, c, [tot])[0].get(tot["id"], {}) if tot else {}
            lines.append("%s: %s" % (self.label(s), _fmt(now.get("p"), 1, "кВт")))
        rows = [[btn(self.label(s), s["id"] + "~m")] for s in self.sites]
        rows += [[btn("🔔 Вечерние отчёты", "Subs")], [btn("ℹ️ О системе", "I")]]
        return View("text", "\n".join(lines), kb={"inline_keyboard": rows})

    def subs(self, conn, chat_id):
        on = {s["id"]: is_subscribed(conn, chat_id, s["id"]) for s in self.sites}
        text = ("<b>🔔 Вечерние отчёты</b>\nКаждый день в %s сюда придёт отчёт по отмеченным объектам, а ночью — "
                "предупреждения, если что-то не выключено. Нажмите на объект, чтобы включить или отключить.\n\n%s" % (
                    self.cfg["reports"]["evening_time"],
                    "\n".join("%s: %s" % (self.label(s), "включено" if on[s["id"]] else "выключено") for s in self.sites)))
        rows = [[btn(("✅ " if on[s["id"]] else "") + self.label(s), "Subt:" + s["id"])] for s in self.sites]
        return View("text", text, kb={"inline_keyboard": rows + [[btn("◀ Начало", "home")]]})

    def ask(self, code, what):
        """Команда без площадки (/power, /now...) — сначала спросить, какой объект."""
        return View("text", "<b>%s</b>\nКакой объект?" % what,
                    kb={"inline_keyboard": [[btn(self.label(s), s["id"] + "~" + code)] for s in self.sites]})

    def custom_period(self, conn, chat_id, text):
        for sid, d in self.dialogs.items():
            d.conn = conn
            v = d.custom_period(chat_id, text)
            if v is not None:
                v.kb = with_site(v.kb, sid)
                return v
        return None

    def handle(self, conn, chat_id, data, admin, title=""):
        for d in self.dialogs.values():   # нажата другая кнопка — ввод «своего периода» больше не ждём
            d.pending.pop(chat_id, None)
        sid, sep, code = data.partition("~")
        if not sep:
            if data in ("home", "m", ""):
                return self.home(conn)
            if data in ("Subs", "Sub"):
                return self.subs(conn, chat_id)
            if data.startswith("Subt:"):
                site = data.split(":", 1)[1]
                if site in self.dialogs:
                    toggle_subscription(conn, chat_id, site, title)
                return self.subs(conn, chat_id)
            if data == "I":
                return View("text", info_text(self.cfg), kb={"inline_keyboard": [[btn("◀ Начало", "home")]]})
            sid, code = self.sites[0]["id"], data   # кнопки сообщений, присланных до появления площадок
        if sid not in self.dialogs:
            return self.home(conn)
        v = self.dialogs[sid].handle(conn, chat_id, code, admin)
        if v is not None:
            v.kb = with_site(v.kb, sid)
        return v


class Dialog:
    def __init__(self, cfg):
        self.cfg = cfg
        self.objs = cfg["objects"]
        self.name = cfg["site_name"]
        # «Все объекты» — верхний уровень без итога (нитки складов выбираются отдельно)
        self.all_mask = sum(1 << i for i, o in enumerate(self.objs) if not o.get("total") and not o.get("parent"))
        self.pending = {}  # chat_id -> mask (энергия) или "W" (рабочее/нерабочее): ждём текст «свой период»

    # ---------- общее ----------
    @staticmethod
    def table(make, fallback, kb):
        """Отчёт таблицей-картинкой; если картинка не построилась — прежним текстом."""
        try:
            png, cap = make()
            if png:
                return View("photo", cap[:1000], png=png, kb=kb)
            return View("text", cap, kb=kb)
        except Exception as e:  # noqa: BLE001
            log.error("отчёт картинкой: %s", e)
            return View("text", fallback(), kb=kb)

    def selected(self, mask):
        full = self.cfg.get("auto_total") and mask & self.all_mask == self.all_mask  # все объекты — сразу и итог
        return [o for i, o in enumerate(self.objs) if mask >> i & 1 or full and o.get("total")]

    def menu(self, admin):
        return View("text", "<b>%s %s</b>\nЧто показать?" % (self.cfg["site_icon"], self.name),
                    kb=menu_kb(admin, len(self.cfg["sites"]) > 1))

    def pick(self, k, mask, title):
        rows, row = [], []
        for i, o in enumerate(self.objs):
            row.append(btn(("✅ " if mask >> i & 1 else "") + (o.get("button") or o.get("short") or o["name"]), "%st:%d:%d" % (k, mask, i)))
            if len(row) == 3:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        all_on = mask & self.all_mask == self.all_mask
        rows.append([btn(("✅ " if all_on else "") + "Все объекты", "%sa:%d" % (k, mask))])
        rows.append([btn("🏠 Меню", "m")] + ([btn("Далее ▶", "%sd:%d" % (k, mask))] if mask else []))
        names = ", ".join(o["name"] for i, o in enumerate(self.objs) if mask >> i & 1) or "не выбраны"
        return View("text", "<b>%s — %s</b>\nВыберите один или несколько объектов и нажмите «Далее».\n\nВыбрано: %s" % (
                        title, self.name, names),
                    kb={"inline_keyboard": rows})

    def periods(self, k, mask, title, items):
        btns = [btn(label, "%sp:%d:%s" % (k, mask, code)) for code, label in items]
        rows = [btns[i:i + 3] for i in range(0, len(btns), 3)]
        rows.append([btn("◀ Объекты", "%s:%d" % (k, mask)), btn("🏠 Меню", "m")])
        names = ", ".join(o["name"] for o in self.selected(mask))
        return View("text", "<b>%s — %s</b>: %s\nЗа какой период?" % (title, self.name, names), kb={"inline_keyboard": rows})

    # ---------- мощность ----------
    def power_now_text(self, objs):
        tz = ZoneInfo(self.cfg["timezone"])
        data, last = query.power_now(self.conn, self.cfg, objs)
        spark = report.sparklines(self.conn)
        lines = ["<b>⚡ Мощность сейчас, %s</b> — данные на %s" % (self.name, last.astimezone(tz).strftime("%H:%M:%S") if last else "—"), ""]
        for o in objs:
            d = data.get(o["id"])
            if not d:
                lines.append("<b>%s</b>: нет данных" % o["name"])
                continue
            ph = " · ".join("L%d %s" % (k + 1, _fmt(v, 1)) for k, v in enumerate(d["ph"]))
            lines.append("<b>%s</b>: %s  (%s)" % (o["name"], _fmt(d["p"], 1, "кВт"), ph))
            if d["min"] is not None:
                lines.append("за минуту: от %s до %s" % (_fmt(d["min"], 1), _fmt(d["max"], 1, "кВт")))
            if spark.get(o["id"]):
                lines.append("<code>%s</code>" % spark[o["id"]])
        lines.append("")
        lines.append("Мощность — среднее за 10 с; тренд — 2 часа, шкала у каждого объекта своя.")
        return "\n".join(lines)

    def power_now_table(self, objs):
        """Мощность сейчас таблицей: P, по фазам, разброс за минуту и тренд за 2 часа."""
        tz = ZoneInfo(self.cfg["timezone"])
        data, last = query.power_now(self.conn, self.cfg, objs)
        spark = report.spark_series(self.conn, 120, 40)
        rows = []
        for o in objs:
            d = data.get(o["id"])
            name = o.get("short") or o["name"]
            sp = {"spark": spark.get(o["id"]), "color": o.get("color") or "#555555"}
            if not d:
                rows.append((o.get("color"), [name, "—", "", "", "", "", sp], bool(o.get("total"))))
                continue
            ph = [_fmt(v, 1) for v in d["ph"]]
            mm = "%s–%s" % (_fmt(d["min"], 1), _fmt(d["max"], 1)) if d["min"] is not None else "—"
            rows.append((None if o.get("total") else o.get("color"), [name, _fmt(d["p"], 1), *ph, mm, sp],
                         bool(o.get("total"))))
        at = last.astimezone(tz).strftime("%H:%M:%S") if last else "—"
        footer = ["P и фазы L1–L3 — средняя активная мощность за 10 с, кВт; «за минуту» — минимум и максимум за 60 с.",
                  "Тренд — последние 2 часа, шкала у каждой строки своя (от 0 до максимума за 2 часа)."]
        blocks = [("Данные на %s" % at, ["Объект", "P, кВт", "L1", "L2", "L3", "за минуту", "тренд 2 ч"], rows)]
        inputs = self.cfg.get("inputs") or []
        if inputs and any(o.get("total") for o in objs):
            pw = query.point_power(self.conn, [i["point"] for i in inputs])
            blocks.append(("По вводам", ["Ввод", "P, кВт", "L1", "L2", "L3", "", ""],
                           [(None, [i["name"], *([_fmt(v, 1) for v in pw[i["point"]]] if i["point"] in pw
                                                 else ["—", "", "", ""]), "", ""], False) for i in inputs]))
        if self.cfg.get("power_note"):
            footer.insert(0, self.cfg["power_note"])
        png = charts.table_png("Мощность сейчас — %s" % self.cfg["site"].split(", ", 1)[-1], blocks,
                               footer, [2.6, 1.15, 0.95, 0.95, 0.95, 1.6, 2.2])
        cap = "Мощность сейчас, %s, %s: " % (self.name, at) + "; ".join(
            "%s %s" % (o["name"], _fmt(data[o["id"]]["p"], 1, "кВт")) for o in objs if o["id"] in data)
        return png, cap

    def power_result(self, mask, period):
        objs = self.selected(mask)
        back = [btn("◀ Объекты", "P:%d" % mask), btn("◀ Период", "Pd:%d" % mask)]
        refresh = btn("🔄 Обновить", "Pp:%d:%s" % (mask, period))
        kb = {"inline_keyboard": [back, [refresh, btn("🏠 Меню", "m")]]}
        tz = ZoneInfo(self.cfg["timezone"])
        if period == "now":
            return self.table(lambda: self.power_now_table(objs), lambda: self.power_now_text(objs), kb)
        minutes = int(period)
        png, stats = charts.chart_power(self.conn, self.cfg, objs, minutes)
        now = query.power_now(self.conn, self.cfg, objs)[0]
        cap = []
        for o in objs:
            if o["id"] not in stats:
                cap.append("%s: нет данных" % o["name"])
                continue
            avg, peak = stats[o["id"]]
            s = "%s: сейчас %s, среднее %s" % (o["name"], _fmt(now.get(o["id"], {}).get("p"), 1), _fmt(avg, 1, "кВт"))
            if peak:
                s += ", макс %s в %s" % (_fmt(peak[0], 1, "кВт"), peak[1].astimezone(tz).strftime("%H:%M:%S"))
            cap.append(s)
        return View("photo", "\n".join(cap)[:1000], png=png, kb=kb)

    # ---------- энергия ----------
    def energy_result(self, mask, code, view=None):
        objs = self.selected(mask)
        start, end, label = query.energy_period(self.cfg, code)
        tz = ZoneInfo(self.cfg["timezone"])
        kb = {"inline_keyboard": [
            [btn("📈 Нарастающим", "Ev:%d:%s:c" % (mask, code)), btn("📊 По часам/дням", "Ev:%d:%s:b" % (mask, code))],
            [btn("🔢 Итог числом", "Ep:%d:%s" % (mask, code))],
            [btn("◀ Объекты", "E:%d" % mask), btn("◀ Период", "Ed:%d" % mask), btn("🏠 Меню", "m")]]}
        if view is None:
            return self.table(lambda: self.energy_table(objs, start, end, label),
                              lambda: self.energy_text(objs, start, end, label), kb)
        span_days = (end - start).total_seconds() / 86400
        if view == "c":
            step, step_min = ("10 minutes", 10) if span_days <= 2 else ("1 hour", 60)
        else:
            step, step_min = ("1 hour", 60) if span_days <= 2 else ("1 day", 1440)
        buckets, series = query.energy_series(self.conn, self.cfg, objs, start, end, step)
        if not buckets:
            return View("text", "<b>🔋 Энергия, %s, %s</b>\nЗа этот период данных нет." % (self.name, label), kb=kb)
        what = "нарастающим итогом" if view == "c" else ("по часам" if step_min == 60 else "по дням")
        png = charts.chart_energy(self.cfg, objs, buckets, series, step_min, "cum" if view == "c" else "bars",
                                  "%s · Энергия, %s — %s" % (self.name, label, what))
        cap = "; ".join("%s %s" % (o["name"], kwh_rub(series[o["id"]][-1], self.cfg)) for o in objs if o["id"] in series)
        return View("photo", ("Итого за период: " + cap)[:1000], png=png, kb=kb)

    def energy_text(self, objs, start, end, label):
        tz = ZoneInfo(self.cfg["timezone"])
        tot, rd = query.energy_totals(self.conn, objs, start, end)
        if not rd:
            return "<b>🔋 Энергия, %s, %s</b>\nЗа этот период данных нет (сбор идёт с %s)." % (
                self.name, label, self.cfg["data_since"])
        t0 = min(v[1] for v in rd.values())
        t1 = max(v[3] for v in rd.values())
        lines = ["<b>🔋 Энергия, %s, %s</b>" % (self.name, label),
                 "Данные с %s по %s" % (t0.astimezone(tz).strftime("%d.%m %H:%M"), t1.astimezone(tz).strftime("%d.%m %H:%M")), ""]
        for o in objs:
            lines.append(("<b>%s</b>: %s" if o.get("total") else "%s: %s") % (o["name"], kwh_rub(tot.get(o["id"]), self.cfg)))
        parts = [o for o in config_mod.for_stack(objs, self.cfg) if o["id"] in tot]  # без двойного счёта ниток
        if len(parts) > 1:
            lines.append("Сумма выбранных: %s" % kwh_rub(sum(tot[o["id"]] for o in parts), self.cfg))
        lines.append("")
        lines.append("<b>Показания счётчиков энергии, кВт·ч</b> (начало → конец):")
        names = {p["id"]: p["name"] for p in self.cfg["points"]}
        for pid, (e0, _, e1, _) in rd.items():
            lines.append("%s: %s → %s" % (names.get(pid, pid), _fmt(e0, 1), _fmt(e1, 1)))
        if tariff_note(self.cfg):
            lines += ["", tariff_note(self.cfg)]
        return "\n".join(lines)

    def energy_table(self, objs, start, end, label):
        """Энергия за период таблицей: объекты (кВт·ч, ₽, доля полосой) и показания счётчиков на начало и конец."""
        tz = ZoneInfo(self.cfg["timezone"])
        tot, rd = query.energy_totals(self.conn, objs, start, end)
        if not rd:
            return None, "🔋 Энергия, %s, %s: за этот период данных нет (сбор идёт с %s)." % (
                self.name, label, self.cfg["data_since"])
        t = tariff(self.cfg) or 0
        t0 = min(v[1] for v in rd.values())
        t1 = max(v[3] for v in rd.values())
        parts = [o for o in config_mod.for_stack(objs, self.cfg) if o["id"] in tot]  # без двойного счёта ниток
        base = sum(tot[o["id"]] for o in parts) if parts else 0
        tot_obj = next((o for o in objs if o.get("total") and o["id"] in tot), None)
        if tot_obj:
            base = tot[tot_obj["id"]]
        rows = []
        for o in objs:
            v = tot.get(o["id"])
            share = ""
            if v is not None and base > 0.05 and not o.get("total"):
                share = {"bar": [(v / base, o.get("color") or "#555555")]}
            pct = "%d%%" % round(v / base * 100) if v is not None and base > 0.05 and not o.get("total") else ""
            rows.append((None if o.get("total") else o.get("color"),
                         [o.get("short") or o["name"], _e(v, self.cfg), _n(v * t) if t and v is not None else "—", pct, share],
                         bool(o.get("total"))))
        if len(parts) > 1 and not tot_obj:
            sm = sum(tot[o["id"]] for o in parts)
            rows.append((None, ["Сумма выбранных", _e(sm, self.cfg), _n(sm * t) if t else "—", "", ""], True))
        names = {p["id"]: p.get("short") or p["name"] for p in self.cfg["points"]}
        mrows = [(None, [names.get(pid, pid), _fmt(e0, 1), _fmt(e1, 1), _fmt(e1 - e0, 1) if e0 is not None and e1 is not None else "—"], False)
                 for pid, (e0, _, e1, _) in rd.items()]
        blocks = [("%s: %s – %s" % (label[:1].upper() + label[1:], t0.astimezone(tz).strftime("%d.%m %H:%M"),
                                     t1.astimezone(tz).strftime("%d.%m %H:%M")),
                   ["Объект", "кВт·ч", "₽", "доля", ""], rows),
                  ("Показания счётчиков энергии (приём), кВт·ч", ["Канал счётчика", "начало", "конец", "разница", ""],
                   [(c, cells + [""], b) for c, cells, b in mrows])]
        footer = ["Доля — от «%s» (или от суммы выбранных объектов, если итог не выбран)." % config_mod.main_total(self.cfg)["name"]]
        if self.cfg.get("energy_note"):
            footer.append(self.cfg["energy_note"])
        if t:
            footer.append("₽ — по тарифу %s ₽/кВт·ч." % _fmt(t, 2).rstrip("0").rstrip(","))
        png = charts.table_png("Энергия — %s" % self.cfg["site"].split(", ", 1)[-1], blocks, footer,
                               [3.4, 1.5, 1.4, 1.1, 2.6])
        cap = "Энергия, %s, %s: " % (self.name, label) + "; ".join("%s %s" % (o["name"], kwh_rub(tot[o["id"]], self.cfg, 1 if self.cfg.get("kwh_decimals") else 0))
                                                   for o in objs if o["id"] in tot)
        return png, cap

    def work_result(self, code):
        start, end, label = query.energy_period(self.cfg, code)
        kb = {"inline_keyboard": [[btn("🔄 Обновить", "Wp:" + code), btn("◀ Период", "W"), btn("🏠 Меню", "m")]]}
        return self.table(lambda: worktime.summary(self.conn, self.cfg, start, end, label),
                          lambda: worktime.text(self.conn, self.cfg, start, end, label), kb)

    def custom_period(self, chat_id, text):
        """Текст «01.11–15.11» после кнопки «Свой период». Возвращает View или None, если ничего не ждали."""
        mask = self.pending.pop(chat_id, None)
        if mask is None:
            return None
        m = PERIOD_RE.search(text)
        if not m:
            self.pending[chat_id] = mask
            return View("text", "Не понял период. Напишите, например: <code>01.11–15.11</code> или "
                                "<code>01.11.2026–30.11.2026</code>.", kb=home_kb())
        year = dt.datetime.now(ZoneInfo(self.cfg["timezone"])).year
        def mk(d, mo, y):
            y = int(y) if y else year
            return dt.date(y + 2000 if y < 100 else y, int(mo), int(d))
        try:
            d1, d2 = mk(*m.group(1, 2, 3)), mk(*m.group(4, 5, 6))
        except ValueError:
            self.pending[chat_id] = mask
            return View("text", "Такой даты нет. Напишите период ещё раз, например: <code>01.11–15.11</code>.", kb=home_kb())
        if d2 < d1:
            d1, d2 = d2, d1
        if mask == "W":
            return self.work_result("c%s-%s" % (d1.strftime("%Y%m%d"), d2.strftime("%Y%m%d")))
        return self.energy_result(mask, "c%s-%s" % (d1.strftime("%Y%m%d"), d2.strftime("%Y%m%d")))

    # ---------- разбор нажатия ----------
    def handle(self, conn, chat_id, data, admin):
        """Возвращает View для нажатой кнопки (или None, если кнопка недоступна этому чату)."""
        self.conn = conn
        parts = data.split(":")
        k = parts[0]
        mask = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        if k == "m":
            return self.menu(admin)
        if k in ("S", "now"):
            return self.table(lambda: report.now_summary(conn, self.cfg), lambda: report.now_report(conn, self.cfg), home_kb())
        if k == "R":
            return self.table(lambda: report.evening_summary(conn, self.cfg, title="Отчёт по запросу", full=admin),
                              lambda: report.evening_report(conn, self.cfg, title="Отчёт по запросу", full=admin), home_kb())
        if k in ("C", "status") and admin:
            return self.table(lambda: report.status_summary(conn, self.cfg), lambda: report.status_report(conn, self.cfg),
                              home_kb())
        if k[0] in ("E", "W") and not admin:
            return None
        if k in ("P", "E"):
            return self.pick(k, mask, "⚡ Мощность" if k == "P" else "🔋 Энергия")
        if k in ("Pt", "Et"):
            return self.pick(k[0], mask ^ (1 << int(parts[2])), "⚡ Мощность" if k[0] == "P" else "🔋 Энергия")
        if k in ("Pa", "Ea"):
            new = mask & ~self.all_mask if mask & self.all_mask == self.all_mask else mask | self.all_mask
            return self.pick(k[0], new, "⚡ Мощность" if k[0] == "P" else "🔋 Энергия")
        if k == "Pd":
            return self.periods("P", mask, "⚡ Мощность", POWER_PERIODS)
        if k == "Ed":
            return self.periods("E", mask, "🔋 Энергия", ENERGY_PERIODS)
        if k == "Pp":
            return self.power_result(mask, parts[2])
        if k == "Ep":
            if parts[2] == "cust":
                self.pending[chat_id] = mask
                return View("text", "<b>🔋 Энергия, " + self.name + " — свой период</b>\nНапишите даты сообщением, например: "
                                    "<code>01.11–15.11</code> или <code>01.11.2026–30.11.2026</code>.", kb=home_kb())
            return self.energy_result(mask, parts[2])
        if k == "Ev":
            return self.energy_result(mask, parts[2], parts[3])
        if k == "W":
            rows = [[btn(label, "Wp:" + code) for code, label in ENERGY_PERIODS[i:i + 3]] for i in (0, 3)]
            rows.append([btn("🏠 Меню", "m")])
            return View("text", "<b>🌗 Рабочее и нерабочее время — " + self.name + "</b>\nЭнергия всего и по каждому объекту: рабочее время — "
                                "будни по производственному календарю РФ с 08:00 до 19:00, нерабочее — с 19:00 до 08:00, "
                                "выходные и праздники.\n\nЗа какой период?", kb={"inline_keyboard": rows})
        if k == "Wp":
            if parts[1] == "cust":
                self.pending[chat_id] = "W"
                return View("text", "<b>🌗 Рабочее и нерабочее, " + self.name + " — свой период</b>\nНапишите даты сообщением, например: "
                                    "<code>01.11–15.11</code> или <code>01.11.2026–30.11.2026</code>.", kb=home_kb())
            return self.work_result(parts[1])
        # старые кнопки из прежних версий
        if k in ("chart", "objs"):
            return self.pick("P", self.all_mask, "⚡ Мощность")
        if k == "energy" and admin:
            return self.pick("E", 0, "🔋 Энергия")
        return self.menu(admin)
