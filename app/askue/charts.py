"""Графики-картинки (PNG) для Telegram. Цвет каждого объекта задан в config.yaml (objects[].color)."""
import datetime as dt
import io
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

from .config import for_stack, top_objects  # noqa: E402

FALLBACK = ["#1f6fd1", "#ff8c00", "#9b4dca", "#2ca02c", "#e0202a", "#a86a32", "#555555"]
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10, "axes.spines.top": False,
                     "axes.spines.right": False, "axes.grid": True, "grid.alpha": 0.3})


def _color(o, n):
    return o.get("color") or FALLBACK[n % len(FALLBACK)]


FAST_MAX_MIN = 30   # до 30 минут — 2-секундные данные, дольше — минутные средние


def _series(conn, oid, minutes, fast):
    view = "object_power_fast" if fast else "object_power_1m"
    with conn.cursor() as cur:
        cur.execute("SELECT ts, p FROM %s WHERE object_id = %%s AND ts > now() - make_interval(mins => %%s) "
                    "ORDER BY ts" % view, (oid, int(minutes)))
        rows = cur.fetchall()
    return [r[0] for r in rows], [r[1] for r in rows]


def _kw(x):
    return ("%.1f" % x).replace(".", ",")


def _span(minutes):
    return "%d мин" % minutes if minutes < 60 else "%d ч" % (minutes // 60)


def _finish(fig, ax, cfg, minutes, title, t_first=None):
    tz = ZoneInfo(cfg["timezone"])
    now = dt.datetime.now(dt.timezone.utc)
    start = now - dt.timedelta(minutes=minutes)
    if t_first is not None and t_first > start:   # данных меньше, чем запрошено, — ось по данным
        start = t_first
    ax.set_xlim(start, now)
    loc = mdates.AutoDateLocator(tz=tz, minticks=4, maxticks=9)
    ax.xaxis.set_major_locator(loc)
    fmt = mdates.ConciseDateFormatter(loc, tz=tz, show_offset=False)
    fmt.formats = ["%Y", "%d.%m", "%d.%m", "%H:%M", "%H:%M", "%H:%M:%S"]
    fmt.zero_formats = ["", "%Y", "%d.%m", "%d.%m", "%H:%M", "%H:%M"]
    ax.xaxis.set_major_formatter(fmt)
    ax.set_ylabel("кВт")
    ax.set_ylim(bottom=0)
    ax.set_title(title, loc="left", fontsize=11, fontweight="bold")
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=130, bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()


def _cell_graphic(ax, c, x0, x1, y):
    """Полоса долей или мини-график внутри ячейки таблицы: x0..x1 по ширине, строка y..y+1."""
    if "bar" in c:
        ax.add_patch(plt.Rectangle((x0, y + 0.28), x1 - x0, 0.44, color="#e6e8ec", lw=0))
        x = x0
        for frac, color in c["bar"]:
            w = max(0.0, min(1.0, frac or 0)) * (x1 - x0)
            if w > 0:
                ax.add_patch(plt.Rectangle((x, y + 0.28), w, 0.44, color=color, lw=0))
            x += w
        return
    vals = c.get("spark") or []
    pts = [(k, v) for k, v in enumerate(vals) if v is not None]
    if len(pts) < 2:
        return
    top = max(v for _, v in pts)
    top = top if top > 0 else 1.0
    n = max(len(vals) - 1, 1)
    xs_ = [x0 + k / n * (x1 - x0) for k, _ in pts]
    ys_ = [y + 0.85 - v / top * 0.7 for _, v in pts]  # ось y таблицы направлена вниз
    color = c.get("color") or "#1f6fd1"
    ax.fill_between(xs_, ys_, [y + 0.85] * len(ys_), color=color, alpha=0.18, lw=0)
    ax.plot(xs_, ys_, color=color, lw=1.4)


def table_png(title, blocks, footer, widths):
    """Таблица-картинка для Telegram (на телефоне текстовая таблица переносится и разваливается).
    blocks: [(подзаголовок, [заголовки столбцов], [(цвет|None, [ячейки], жирная?)])]; ячейка — строка,
    (строка, цвет текста), {"bar": [(доля 0..1, цвет), ...]} — полоса долей на ширину ячейки, или
    {"spark": [значения], "color": цвет} — мини-график (шкала своя в каждой строке). Первый столбец — слева,
    остальные — по правому краю. widths — относительные ширины столбцов."""
    n = sum(len(rows) + 2 for _, _, rows in blocks) + 1.2
    W = sum(widths)
    fig = plt.figure(figsize=(7.2, 0.36 * n + 0.25 + 0.2 * len(footer)))
    ax = fig.add_axes([0.02, 0.0, 0.96, 1.0])
    ax.axis("off")
    ax.set_xlim(0, W)
    ax.set_ylim(n + 0.35 * len(footer) + 0.2, -0.2)
    ax.text(0, 0.5, title, fontsize=13.5, fontweight="bold", va="center")
    xs = [sum(widths[:i + 1]) for i in range(len(widths))]
    y = 1.4
    for sub, head, rows in blocks:
        ax.text(0, y + 0.3, sub, fontsize=11.5, fontweight="bold", color="#333333", va="center")
        y += 1
        for i, h in enumerate(head):
            ax.text(0.05 if i == 0 else xs[i] - 0.08, y + 0.25, h, fontsize=9.5, color="#666666",
                    ha="left" if i == 0 else "right", va="center")
        ax.plot([0, W], [y + 0.55, y + 0.55], color="#999999", lw=0.8)
        y += 0.6
        for k, (color, cells, bold) in enumerate(rows):
            if bold:
                ax.plot([0, W], [y, y], color="#999999", lw=0.8)
            elif k % 2:
                ax.axhspan(y, y + 1, color="#f2f4f7", lw=0)
            if color:
                ax.add_patch(plt.Rectangle((0.06, y + 0.3), 0.17, 0.4, color=color, lw=0))
            for i, c in enumerate(cells):
                if isinstance(c, dict):  # графический элемент ячейки: полоса долей или мини-график
                    _cell_graphic(ax, c, (0.33 if i == 0 else xs[i - 1] + 0.12), xs[i] - 0.08, y)
                    continue
                c, fg = c if isinstance(c, tuple) else (c, "black")  # (текст, цвет) — цветная ячейка
                ax.text(0.33 if i == 0 else xs[i] - 0.08, y + 0.5, c, fontsize=11, va="center", color=fg,
                        ha="left" if i == 0 else "right",
                        fontweight="bold" if bold or fg != "black" else "normal")
            y += 1
        y += 0.4
    for line in footer:
        ax.text(0, y, line, fontsize=8.5, color="#666666", va="center")
        y += 0.35
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=170, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return buf.getvalue()


def chart_objects(conn, cfg, minutes=180):
    """Мощность всех объектов: до 6 ч — линии (до 30 мин по 2-секундным данным, дольше по минутным
    средним), больше 6 ч — слоями по минутным средним."""
    fast = minutes <= FAST_MAX_MIN
    objs = top_objects(cfg)
    fig, ax = plt.subplots(figsize=(8, 4.6))
    t_first = None
    if minutes <= 360:
        for n, o in enumerate(objs):
            t, p = _series(conn, o["id"], minutes, fast)
            if t:
                t_first = min(t_first or t[0], t[0])
                ax.plot(t, p, lw=1.4, color=_color(o, n), label="%s  %s кВт" % (o["name"], _kw(p[-1])))
        title = "Мощность объектов за %s (%s)" % (_span(minutes), "каждые 2 с" if fast else "средние за минуту")
    else:
        series = [(o, *_series(conn, o["id"], minutes, False)) for o in objs]
        times = sorted({x for _, t, _ in series for x in t})
        stacks = []
        for o, t, p in series:
            d = dict(zip(t, p))
            stacks.append([d.get(x, 0) or 0 for x in times])
        if times:
            t_first = times[0]
            ax.stackplot(times, stacks, colors=[_color(o, n) for n, o in enumerate(objs)], alpha=0.9,
                         labels=["%s  %s кВт" % (o["name"], _kw(s[-1])) for (o, _, _), s in zip(series, stacks)])
        title = "Мощность объектов за %s, слоями (сумма = вся база)" % _span(minutes)
    ax.legend(loc="upper left", fontsize=8, ncol=3, frameon=True, framealpha=0.85, edgecolor="none")
    return _finish(fig, ax, cfg, minutes, title, t_first)


def chart_power(conn, cfg, objs, minutes):
    """Мощность выбранных объектов за период. Один объект — линия среднего и полоса мин–макс по 2-с данным.
    Возвращает (png, {oid: (среднее, (пик, время) или None)})."""
    from . import query
    fig, ax = plt.subplots(figsize=(8, 4.4))
    stats, t_first = {}, None
    single = len(objs) == 1
    parts = for_stack(objs, cfg)
    stack = {o["id"]: None for o in parts} if cfg.get("stack_power") and len(parts) > 1 else {}  # слоями
    for n, o in enumerate(objs):
        rows = query.power_series(conn, o["id"], minutes)
        if not rows:
            continue
        if o["id"] in stack:
            stack[o["id"]] = (o, _color(o, n), {r[0]: r[1] for r in rows})
        t = [r[0] for r in rows]
        p = [r[1] for r in rows]
        t_first = min(t_first or t[0], t[0])
        col = _color(o, n)
        if single and any(r[2] is not None for r in rows):
            lo = [r[2] if r[2] is not None else r[1] for r in rows]
            hi = [r[3] if r[3] is not None else r[1] for r in rows]
            ax.fill_between(t, lo, hi, color=col, alpha=0.2, lw=0, label="мин–макс (по 2-с данным)")
        if o["id"] not in stack:
            ax.plot(t, p, lw=1.6 if single else 1.4, color="#111111" if stack else col, zorder=3,
                    label="%s  %s кВт" % (o["name"], _kw(p[-1])) if stack else o["name"],
                    drawstyle="steps-post" if minutes > 15 else "default")
        stats[o["id"]] = (sum(p) / len(p), query.power_peak(conn, o["id"], minutes))
    layers = [v for v in stack.values() if v]
    if layers:
        times = sorted({x for _, _, d in layers for x in d})
        ax.stackplot(times, [[d.get(x) or 0 for x in times] for _, _, d in layers], colors=[c for _, c, _ in layers],
                     alpha=0.85, lw=0, step="post" if minutes > 15 else None,
                     labels=["%s  %s кВт" % (o.get("short") or o["name"], _kw(d[max(d)])) for o, _, d in layers])
    step = query.POWER_STEP.get(minutes, 1)
    how = "каждые 2 с" if step == 0 else "средние за %d мин" % step
    names = "%s · %s" % (cfg["site_name"], ", ".join(o["name"] for o in parts or objs)
                         if len(parts or objs) <= 3 else "объектов: %d" % len(parts or objs))
    if single:
        ax.legend(loc="upper left", fontsize=8, ncol=3, frameon=True, framealpha=0.85, edgecolor="none")
    else:
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.1), fontsize=8, ncol=4, frameon=False)
    return _finish(fig, ax, cfg, minutes, "%s — мощность за %s (%s)" % (names, _span(minutes), how), t_first), stats


def chart_energy(cfg, objs, buckets, series, step_min, mode, title):
    """mode='cum' — нарастающим итогом (линии), mode='bars' — расход за каждый интервал (столбики).
    «Вся база» среди нескольких объектов рисуется чёрной ступенькой поверх (она равна сумме вводов)."""
    tz = ZoneInfo(cfg["timezone"])
    fig, ax = plt.subplots(figsize=(8, 4.4))
    step = dt.timedelta(minutes=step_min)
    ends = [b + step for b in buckets]
    shown = [(n, o) for n, o in enumerate(objs) if o["id"] in series]
    if mode == "cum":
        for n, o in shown:
            ax.plot([buckets[0]] + ends if buckets else [], [0.0] + series[o["id"]] if buckets else [],
                    lw=1.6, color=_color(o, n), label="%s  %s кВт·ч" % (o["name"], _kw(series[o["id"]][-1]) if series[o["id"]] else "—"))
        ax.set_ylabel("кВт·ч с начала периода")
    else:
        bars = {o["id"]: [v - (series[o["id"]][i - 1] if i else 0.0) for i, v in enumerate(series[o["id"]])] for _, o in shown}
        width = step * 0.85
        ids = {o["id"] for o in for_stack([o for _, o in shown], cfg)}
        stack_objs = [(n, o) for n, o in shown if o["id"] in ids] or shown  # только «Вся база» — её и рисуем
        bottom = [0.0] * len(buckets)
        for n, o in stack_objs:
            vals = bars[o["id"]]
            ax.bar(buckets, vals, width=width, bottom=bottom, align="edge", color=_color(o, n),
                   label="%s  %s кВт·ч" % (o["name"], _kw(sum(vals))))
            bottom = [a + b for a, b in zip(bottom, vals)]
        for n, o in shown:
            if o.get("total") and len(shown) > 1:
                ax.step(buckets + [ends[-1]], bars[o["id"]] + [bars[o["id"]][-1]], where="post",
                        color="#111111" if not o.get("balance") else (o.get("color") or "#111111"),
                        ls="-" if not o.get("balance") else "--", lw=1.4,
                        label="%s  %s кВт·ч" % (o["name"], _kw(sum(bars[o["id"]]))))
        ax.set_ylabel("кВт·ч за %s" % ("час" if step_min == 60 else "сутки" if step_min == 1440 else "%d мин" % step_min))
    if buckets:
        ax.set_xlim(buckets[0], ends[-1])
    loc = mdates.AutoDateLocator(tz=tz, minticks=4, maxticks=10)
    fmt = mdates.ConciseDateFormatter(loc, tz=tz, show_offset=False)
    fmt.formats = ["%Y", "%d.%m", "%d.%m", "%H:%M", "%H:%M", "%H:%M:%S"]
    fmt.zero_formats = ["", "%Y", "%d.%m", "%d.%m", "%H:%M", "%H:%M"]
    ax.xaxis.set_major_locator(loc)
    ax.xaxis.set_major_formatter(fmt)
    ax.set_ylim(bottom=0)
    # подписи под графиком, чтобы не закрывали столбики и линии
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.1), fontsize=8, ncol=3, frameon=False)
    ax.set_title(title, loc="left", fontsize=11, fontweight="bold")
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=130, bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()


def chart_object(conn, cfg, oid, minutes=1440, night_kw=None):
    o = next(x for x in cfg["objects"] if x["id"] == oid)
    t, p = _series(conn, oid, minutes, minutes <= FAST_MAX_MIN)
    col = _color(o, 0)
    fig, ax = plt.subplots(figsize=(8, 4.2))
    if t:
        ax.plot(t, p, lw=1.4, color=col)
        ax.fill_between(t, p, alpha=0.18, color=col)
    if o.get("night_max_kw") is not None:
        ax.axhline(o["night_max_kw"], color="#e0202a", ls="--", lw=1.2, label="ночной порог")
    if night_kw is not None:
        ax.axhline(night_kw, color="#555555", ls=":", lw=1.2, label="обычно ночью")
    if o.get("night_max_kw") is not None or night_kw is not None:
        ax.legend(loc="upper left", fontsize=8, frameon=False)
    now_txt = (" — сейчас %s кВт" % _kw(p[-1])) if p else ""
    return _finish(fig, ax, cfg, minutes, "%s за %s%s" % (o["name"], _span(minutes), now_txt), t[0] if t else None)
