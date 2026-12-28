"""Аналитика и отчётность (П-13, С-16; ПР 7-8 «Сформировать аналитический отчёт»).

Каждый отчёт возвращает {"title", "columns": [(ключ, заголовок)], "rows": [...], "totals": {...}} — одна форма
для экрана и для выгрузки в XLSX."""
from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime, time, timedelta
import statistics

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..errors import DomainError
from ..models import (ORDER_STATUSES, Batch, DailySales, Forecast, ForecastRun, Location, Product, PurchaseOrder, PurchaseOrderLine, Sale, SaleLine, StockoutDay,
                      StockMove, Supplier, WriteOff, WriteOffReason)
from . import tsmodels as tm

GROUP_BY = {"product": "Товар", "group": "Группа", "location": "Место", "day": "День", "week": "Неделя",
            "month": "Месяц"}


def _period(date_from: date | None, date_to: date | None) -> tuple[date, date]:
    date_to = date_to or date.today()
    date_from = date_from or date_to - timedelta(days=29)
    if date_from > date_to:
        raise DomainError("Начало периода позже конца")
    if (date_to - date_from).days > 3 * 366:
        raise DomainError("Период отчёта — не больше трёх лет")
    return date_from, date_to


def _week(d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-Н{w:02d}"


def _key(gb: str, product: Product, loc_name: str, day: date) -> str:
    return {"product": lambda: product.name, "group": lambda: product.group.name, "location": lambda: loc_name,
            "day": lambda: day.isoformat(), "week": lambda: _week(day),
            "month": lambda: f"{day.year}-{day.month:02d}"}[gb]()


def _refs(db: Session):
    prods = {p.id: p for p in db.query(Product).all()}
    for p in prods.values():
        _ = p.group
    locs = {x.id: x.name for x in db.query(Location).all()}
    return prods, locs


def _check_gb(gb: str):
    if gb not in GROUP_BY:
        raise DomainError("Группировка: " + ", ".join(GROUP_BY))


# ---------------------------------------------------------------- продажи
def sales(db: Session, date_from=None, date_to=None, group_by="group", location_id=None) -> dict:
    _check_gb(group_by)
    a, b = _period(date_from, date_to)
    prods, locs = _refs(db)
    q = (db.query(SaleLine.product_id, Sale.location_id, Sale.day, func.sum(SaleLine.qty),
                  func.sum(SaleLine.qty * SaleLine.price - SaleLine.discount), func.sum(SaleLine.qty * SaleLine.cost))
         .join(Sale).filter(Sale.day >= a, Sale.day <= b))
    if location_id:
        q = q.filter(Sale.location_id == location_id)
    agg = defaultdict(lambda: {"qty": 0.0, "revenue": 0.0, "cost": 0.0})
    for pid, lid, day, qty, rev, cost in q.group_by(SaleLine.product_id, Sale.location_id, Sale.day):
        r = agg[_key(group_by, prods[pid], locs[lid], day)]
        r["qty"] += qty or 0
        r["revenue"] += rev or 0
        r["cost"] += cost or 0
    rows = []
    for k, r in agg.items():
        margin = r["revenue"] - r["cost"]
        rows.append({"key": k, "qty": round(r["qty"], 1), "revenue": round(r["revenue"], 2),
                     "cost": round(r["cost"], 2), "margin": round(margin, 2),
                     "margin_pct": round(margin / r["revenue"] * 100, 1) if r["revenue"] else None})
    rows.sort(key=lambda r: r["key"] if group_by in ("day", "week", "month") else -r["revenue"])
    tot_rev = sum(r["revenue"] for r in rows)
    tot_cost = sum(r["cost"] for r in rows)
    return {"title": f"Продажи за {a:%d.%m.%Y}–{b:%d.%m.%Y}",
            "columns": [("key", GROUP_BY[group_by]), ("qty", "Количество"), ("revenue", "Выручка, руб."),
                        ("cost", "Себестоимость, руб."), ("margin", "Маржа, руб."), ("margin_pct", "Маржа, %")],
            "rows": rows, "totals": {"key": "Итого", "qty": round(sum(r["qty"] for r in rows), 1),
                                     "revenue": round(tot_rev, 2), "cost": round(tot_cost, 2),
                                     "margin": round(tot_rev - tot_cost, 2),
                                     "margin_pct": round((tot_rev - tot_cost) / tot_rev * 100, 1) if tot_rev else None}}


# ---------------------------------------------------------------- списания
def received_cost(db: Session, a: date, b: date, location_id: int | None = None) -> float:
    v = db.query(func.coalesce(func.sum(StockMove.qty * StockMove.cost), 0.0)).filter(
        StockMove.kind == "receipt", StockMove.day >= a, StockMove.day <= b,
        StockMove.location_id == location_id if location_id is not None else True).scalar()
    return float(v)


def writeoffs(db: Session, date_from=None, date_to=None, group_by="group", location_id=None) -> dict:
    if group_by not in GROUP_BY and group_by != "reason":
        raise DomainError("Группировка: " + ", ".join(list(GROUP_BY) + ["reason"]))
    a, b = _period(date_from, date_to)
    prods, locs = _refs(db)
    reasons = {r.id: r.name for r in db.query(WriteOffReason)}
    q = (db.query(WriteOff.reason_id, Batch.product_id, Batch.location_id, WriteOff.ts, WriteOff.qty, WriteOff.cost)
         .join(Batch, WriteOff.batch_id == Batch.id)
         .filter(WriteOff.ts >= datetime.combine(a, time.min), WriteOff.ts <= datetime.combine(b, time.max)))
    if location_id:
        q = q.filter(Batch.location_id == location_id)
    agg = defaultdict(lambda: {"qty": 0.0, "cost": 0.0, "acts": 0})
    for rid, pid, lid, ts, qty, cost in q:
        k = reasons[rid] if group_by == "reason" else _key(group_by, prods[pid], locs[lid], ts.date())
        agg[k]["qty"] += qty
        agg[k]["cost"] += qty * cost
        agg[k]["acts"] += 1
    purchased = received_cost(db, a, b, location_id=location_id)
    rows = [{"key": k, "qty": round(v["qty"], 1), "cost": round(v["cost"], 2), "items": v["acts"],
             "share_pct": round(v["cost"] / purchased * 100, 2) if purchased else None}
            for k, v in sorted(agg.items(), key=lambda kv: -kv[1]["cost"])]
    total = sum(r["cost"] for r in rows)
    return {"title": f"Списания за {a:%d.%m.%Y}–{b:%d.%m.%Y}",
            "columns": [("key", "Причина" if group_by == "reason" else GROUP_BY[group_by]), ("qty", "Количество"),
                        ("cost", "Себестоимость, руб."), ("items", "Позиций"),
                        ("share_pct", "Доля от закупок, %")],
            "rows": rows,
            "totals": {"key": "Итого", "qty": round(sum(r["qty"] for r in rows), 1), "cost": round(total, 2),
                       "items": sum(r["items"] for r in rows),
                       "share_pct": round(total / purchased * 100, 2) if purchased else None},
            "note": f"Закуплено (оприходовано) за период: {purchased:,.2f} руб.".replace(",", " ")}


# ---------------------------------------------------------------- оборачиваемость
def turnover(db: Session, date_from=None, date_to=None, group_by="product", location_id=None) -> dict:
    """Средний запас (по движениям на конец каждого дня) / среднедневные продажи = оборачиваемость в днях."""
    if group_by not in ("product", "group", "location"):
        raise DomainError("Группировка: product, group или location")
    a, b = _period(date_from, date_to)
    ndays = (b - a).days + 1
    prods, locs = _refs(db)
    mq = db.query(StockMove.product_id, StockMove.location_id, StockMove.day, func.sum(StockMove.qty)).filter(
        StockMove.day <= b)
    if location_id:
        mq = mq.filter(StockMove.location_id == location_id)
    moves = defaultdict(list)
    for pid, lid, day, qty in mq.group_by(StockMove.product_id, StockMove.location_id, StockMove.day):
        moves[(pid, lid)].append((day, qty))
    stock_sum = defaultdict(float)
    for k, lst in moves.items():
        lst.sort()
        days = [d for d, _ in lst]
        cum, acc = [], 0.0
        for _, q in lst:
            acc += q
            cum.append(acc)
        total = 0.0
        for i in range(ndays):
            d = a + timedelta(days=i)
            j = bisect_right(days, d) - 1
            total += max(0.0, cum[j]) if j >= 0 else 0.0
        stock_sum[k] = total / ndays
    sq = (db.query(SaleLine.product_id, Sale.location_id, func.sum(SaleLine.qty)).join(Sale)
          .filter(Sale.day >= a, Sale.day <= b))
    if location_id:
        sq = sq.filter(Sale.location_id == location_id)
    sold = {(p, l): q for p, l, q in sq.group_by(SaleLine.product_id, Sale.location_id)}
    agg = defaultdict(lambda: {"avg_stock": 0.0, "sold": 0.0})
    for k in set(stock_sum) | set(sold):
        pid, lid = k
        key = {"product": prods[pid].name, "group": prods[pid].group.name, "location": locs[lid]}[group_by]
        agg[key]["avg_stock"] += stock_sum.get(k, 0.0)
        agg[key]["sold"] += sold.get(k, 0.0) or 0.0
    rows = []
    for k, v in agg.items():
        per_day = v["sold"] / ndays
        rows.append({"key": k, "avg_stock": round(v["avg_stock"], 1), "sold": round(v["sold"], 1),
                     "per_day": round(per_day, 2),
                     "turnover_days": round(v["avg_stock"] / per_day, 1) if per_day > 0 else None})
    rows.sort(key=lambda r: -(r["turnover_days"] or 1e9))
    s_avg = sum(r["avg_stock"] for r in rows)
    s_sold = sum(r["sold"] for r in rows)
    return {"title": f"Оборачиваемость за {a:%d.%m.%Y}–{b:%d.%m.%Y}",
            "columns": [("key", GROUP_BY[group_by]), ("avg_stock", "Средний запас"), ("sold", "Продано"),
                        ("per_day", "Продаж в день"), ("turnover_days", "Оборачиваемость, дней")],
            "rows": rows, "totals": {"key": "Итого", "avg_stock": round(s_avg, 1), "sold": round(s_sold, 1),
                                     "per_day": round(s_sold / ndays, 2),
                                     "turnover_days": round(s_avg / (s_sold / ndays), 1) if s_sold else None}}


# ---------------------------------------------------------------- точность прогноза
def accuracy(db: Session, date_from=None, date_to=None, group_by="group", location_id=None) -> dict:
    """WAPE и bias недельного прогноза: для каждого дня берётся прогноз последнего расчёта, сделанного
    не позже этого дня; сравнение по неделям с фактом продаж."""
    if group_by not in ("group", "product", "location", "week"):
        raise DomainError("Группировка: group, product, location или week")
    a, b = _period(date_from, date_to)
    b = min(b, date.today() - timedelta(days=1))
    prods, locs = _refs(db)
    # A backdated run is not historical evidence: only runs completed before
    # the target calendar day are eligible, excluding same-day partial sales.
    runs = sorted((r.base_date, r.id, r.finished_at.date()) for r in db.query(ForecastRun).filter(
        ForecastRun.status == "ok", ForecastRun.finished_at.is_not(None),
        ForecastRun.base_date <= b, ForecastRun.base_date >= a - timedelta(days=60)))
    if not runs:
        return {"title": "Точность прогноза", "columns": [("key", "—")], "rows": [], "totals": {},
                "note": "За период нет рассчитанных прогнозов"}
    fc = defaultdict(float)
    act = defaultdict(float)
    by_run = defaultdict(list)
    d = a
    while d <= b:
        eligible = [r for r in runs if r[0] <= d and r[2] < d]
        if eligible:
            by_run[eligible[-1][1]].append(d)
        d += timedelta(days=1)
    by_location = group_by == "location"
    for rid, days in by_run.items():
        q = db.query(Forecast.product_id, Forecast.day, func.sum(Forecast.p50)).filter(
            Forecast.run_id == rid, Forecast.day.in_(days))
        if location_id:
            q = q.filter(Forecast.location_id == location_id)
        if by_location:
            q = q.add_columns(Forecast.location_id).group_by(Forecast.location_id)
        for pid, day, value, *place in q.group_by(Forecast.product_id, Forecast.day):
            fc[(pid, day, place[0] if place else None)] += value
    covered = {day for _, day, _ in fc}
    sq = (db.query(SaleLine.product_id, Sale.day, func.sum(SaleLine.qty)).join(Sale)
          .filter(Sale.day >= a, Sale.day <= b))
    if location_id:
        sq = sq.filter(Sale.location_id == location_id)
    else:
        sale_locs = [x.id for x in db.query(Location).filter(Location.type.in_(("salon", "online")))]
        sq = sq.filter(Sale.location_id.in_(sale_locs))
    if by_location:
        sq = sq.add_columns(Sale.location_id).group_by(Sale.location_id)
    for pid, day, value, *place in sq.group_by(SaleLine.product_id, Sale.day):
        if day in covered:
            act[(pid, day, place[0] if place else None)] += value
    # No transaction record is not proof of a zero-sale day. Compare only
    # explicit observed sales; unforecast observed items in covered days score as zero.
    fc = {k: v for k, v in fc.items() if k in act}
    cell_f, cell_a = defaultdict(float), defaultdict(float)
    for daily, weekly in ((fc, cell_f), (act, cell_a)):
        for (pid, day, lid), value in daily.items():
            if pid in prods:
                key = locs[lid] if by_location else _acc_key(group_by, prods[pid])
                weekly[(key, _week(day))] += value
    keys = set(cell_f) | set(cell_a)
    rows = []
    groups = sorted({k[0] for k in keys}) if group_by != "week" else sorted({k[1] for k in keys})
    for gkey in groups:
        ks = [k for k in keys if (k[0] if group_by != "week" else k[1]) == gkey]
        A = [cell_a[k] for k in ks]
        F = [cell_f[k] for k in ks]
        w, bs = tm.wape(A, F), tm.bias(A, F)
        rows.append({"key": gkey, "actual": round(sum(A), 1), "forecast": round(sum(F), 1),
                     "wape_pct": round(w * 100, 1) if w is not None else None,
                     "bias_pct": round(bs * 100, 1) if bs is not None else None})
    A = [cell_a[k] for k in keys]
    F = [cell_f[k] for k in keys]
    w, bs = tm.wape(A, F), tm.bias(A, F)
    return {"title": f"Точность недельного прогноза за {a:%d.%m.%Y}–{b:%d.%m.%Y}",
            "columns": [("key", {"group": "Группа", "product": "Товар", "location": "Место", "week": "Неделя"}[group_by]),
                        ("actual", "Факт"), ("forecast", "Прогноз P50"), ("wape_pct", "WAPE, %"),
                        ("bias_pct", "Смещение, %")],
            "rows": rows, "totals": {"key": "Итого", "actual": round(sum(A), 1), "forecast": round(sum(F), 1),
                                     "wape_pct": round(w * 100, 1) if w is not None else None,
                                     "bias_pct": round(bs * 100, 1) if bs is not None else None},
            "note": "Только завершённые до начала целевого дня прогнозы, сравнение с зарегистрированными продажами (не истинным спросом). Отсутствие записи не считается нулём. Цель WAPE ≤ 25 %."}


def _acc_key(gb: str, p: Product) -> str:
    return p.group.name if gb in ("group", "week") else p.name


# ---------------------------------------------------------------- ABC / XYZ
def abcxyz(db: Session, date_from=None, date_to=None, group_by="product", location_id=None) -> dict:
    a, b = _period(date_from or (date_to or date.today()) - timedelta(days=89), date_to)
    prods, _ = _refs(db)
    q = (db.query(SaleLine.product_id, Sale.day, func.sum(SaleLine.qty),
                  func.sum(SaleLine.qty * SaleLine.price - SaleLine.discount))
         .join(Sale).filter(Sale.day >= a, Sale.day <= b))
    if location_id:
        q = q.filter(Sale.location_id == location_id)
    rev = defaultdict(float)
    weekly = defaultdict(lambda: defaultdict(float))
    for pid, day, qty, r in q.group_by(SaleLine.product_id, Sale.day):
        rev[pid] += r or 0
        weekly[pid][(day - a).days // 7] += qty or 0
    nweeks = max(1, ((b - a).days + 1) // 7)
    total = sum(max(v, 0) for v in rev.values())
    rows, acc = [], 0.0
    for pid, r in sorted(rev.items(), key=lambda kv: -kv[1]):
        share = acc / total if total else 1
        abc = "A" if share < 0.8 else ("B" if share < 0.95 else "C")
        acc += max(r, 0)
        w = [weekly[pid].get(i, 0.0) for i in range(nweeks)]
        mean = statistics.mean(w)
        cv = statistics.pstdev(w) / mean if mean > 0 else None
        xyz = "Z" if cv is None or cv > 0.25 else ("Y" if cv > 0.10 else "X")
        rows.append({"key": prods[pid].name, "group": prods[pid].group.name, "revenue": round(r, 2),
                     "share_pct": round(r / total * 100, 2) if total else None, "abc": abc,
                     "cv_pct": round(cv * 100, 1) if cv is not None else None, "xyz": xyz, "class": abc + xyz})
    return {"title": f"ABC/XYZ-анализ ассортимента за {a:%d.%m.%Y}–{b:%d.%m.%Y}",
            "columns": [("key", "Товар"), ("group", "Группа"), ("revenue", "Выручка, руб."), ("share_pct", "Доля, %"),
                        ("abc", "ABC"), ("cv_pct", "Вариация спроса, %"), ("xyz", "XYZ"), ("class", "Класс")],
            "rows": rows, "totals": {"key": "Итого", "revenue": round(total, 2)},
            "note": "ABC — по выручке (A — 80 %, B — 15 %, C — 5 %); XYZ — по вариации недельных продаж "
                    "(X ≤ 10 %, Y ≤ 25 %, Z — больше)"}


# ---------------------------------------------------------------- закупки
def purchases(db: Session, date_from=None, date_to=None, group_by="supplier", location_id=None) -> dict:
    a, b = _period(date_from, date_to)
    q = (db.query(PurchaseOrder).join(Supplier)
         .filter(PurchaseOrder.order_date >= a, PurchaseOrder.order_date <= b))
    agg = defaultdict(lambda: {"orders": 0, "sum": 0.0, "received": 0.0, "ordered_qty": 0.0, "received_qty": 0.0})
    if location_id is not None:
        q = q.filter(PurchaseOrder.location_id == location_id)
    for o in q:
        k = o.supplier.name if group_by == "supplier" else ORDER_STATUSES[o.status]
        r = agg[k]
        r["orders"] += 1
        if o.status != "cancelled":
            r["sum"] += o.total
        for ln in o.lines:
            if ln.received_qty is not None:
                r["received"] += ln.received_qty * ln.price
                r["received_qty"] += ln.received_qty
                r["ordered_qty"] += ln.ordered_qty
    rows = [{"key": k, "orders": v["orders"], "sum": round(v["sum"], 2), "received": round(v["received"], 2),
             "fill_pct": round(v["received_qty"] / v["ordered_qty"] * 100, 1) if v["ordered_qty"] else None}
            for k, v in sorted(agg.items(), key=lambda kv: -kv[1]["sum"])]
    return {"title": f"Закупки за {a:%d.%m.%Y}–{b:%d.%m.%Y}",
            "columns": [("key", "Поставщик" if group_by == "supplier" else "Статус"), ("orders", "Заказов"),
                        ("sum", "Сумма заказов, руб."), ("received", "Принято на сумму, руб."),
                        ("fill_pct", "Выполнение поставок, %")],
            "rows": rows, "totals": {"key": "Итого", "orders": sum(r["orders"] for r in rows),
                                     "sum": round(sum(r["sum"] for r in rows), 2),
                                     "received": round(sum(r["received"] for r in rows), 2)}}


def calibration(db: Session, date_from=None, date_to=None, group_by="group", location_id=None) -> dict:
    """Coverage and pinball on genuine as-of forecast runs and explicit targets."""
    from .backtest import quantile_metrics
    if group_by not in ("group", "product", "horizon"):
        raise DomainError("Группировка: group, product или horizon")
    a,b=_period(date_from,date_to)
    b=min(b,date.today()-timedelta(days=1))
    if (b-a).days>89:
        raise DomainError("Калибровка: период не более 90 дней")
    prods,_=_refs(db)
    locs=[location_id] if location_id is not None else [x.id for x in db.query(Location).filter(Location.type.in_(("salon","online")))]
    fq=db.query(Forecast,ForecastRun).join(ForecastRun).filter(
        Forecast.day>=a,Forecast.day<=b,Forecast.location_id.in_(locs),ForecastRun.status=="ok",
        ForecastRun.finished_at.is_not(None),ForecastRun.base_date>=a-timedelta(days=60))
    chosen={}
    for f,r in fq:
        if r.finished_at.date()>=f.day or r.base_date>f.day:
            continue
        key=(f.product_id,f.location_id,f.day)
        rank=(r.base_date,r.id)
        if key not in chosen or rank>chosen[key][0]:
            chosen[key]=(rank,f,(f.day-r.base_date).days+1)
    actual={(p,l,d):float(q) for p,l,d,q in db.query(DailySales.product_id,DailySales.location_id,DailySales.day,DailySales.qty)
            .filter(DailySales.day>=a,DailySales.day<=b,DailySales.location_id.in_(locs))}
    censored={(p,l,d) for p,l,d in db.query(StockoutDay.product_id,StockoutDay.location_id,StockoutDay.day)
              .filter(StockoutDay.day>=a,StockoutDay.day<=b,StockoutDay.location_id.in_(locs))}
    groups=defaultdict(list)
    accepted=[]
    for key,(_,f,lead) in chosen.items():
        qty=actual.get(key)
        if qty is None or qty<0 or key in censored:
            continue
        p=prods[f.product_id]
        label=f"День {lead}" if group_by=="horizon" else (p.group.name if group_by=="group" else p.name)
        row={"actual":qty,"p50":f.p50,"p80":f.p80,"p95":f.p95}
        groups[label].append(row)
        accepted.append(row)
    def out(label,items):
        quant=quantile_metrics(items)
        row={"key":label,"n":len(items)}
        for name,v in quant.items():
            row[name+"_coverage_pct"]=round(v["coverage"]*100,2) if v["coverage"] is not None else None
            row[name+"_pinball"]=round(v["pinball_loss"],3) if v["pinball_loss"] is not None else None
        return row
    columns=[("key",{"group":"Группа","product":"Товар","horizon":"Горизонт"}[group_by]),("n","Наблюдений")]
    for name in ("p50","p80","p95"):
        columns += [(name+"_coverage_pct",f"{name.upper()} покрытие, %"),(name+"_pinball",f"{name.upper()} pinball, ед.")]
    return {"title":f"Калибровка на наблюдаемых продажах {a:%d.%m.%Y}–{b:%d.%m.%Y}",
            "columns":columns,"rows":[out(k,v) for k,v in sorted(groups.items())],
            "totals":out("Итого",accepted),
            "note":f"Принято {len(accepted)} из {len(chosen)} прогнозных товаро-дней. Исключены отсутствующий факт, отрицательные нетто-продажи и дни дефицита. Прогноз должен быть завершён до целевого календарного дня. P50 — центральный прогноз, покрытие 50/80/95 % проверяется, но не гарантируется. Pinball сравним только в одинаковых единицах."}


def planning_quality(db: Session, date_from=None, date_to=None, group_by="group", location_id=None) -> dict:
    """Measured activity, not a reconstruction of unobserved demand."""
    if group_by not in ("group", "product"):
        raise DomainError("Группировка: group или product")
    a,b = _period(date_from,date_to)
    if (b-a).days > 89:
        raise DomainError("Качество планирования: период не более 90 дней")
    prods, _ = _refs(db)
    def key(pid):
        return prods[pid].group.name if group_by=="group" else prods[pid].name
    agg = defaultdict(lambda: {"sold":0., "discounted":0., "waste":0., "days":0, "stockouts":0,
                               "alpha_sum":0., "alpha_weight":0.})
    sq = db.query(SaleLine.product_id,func.sum(SaleLine.qty)).join(Sale).filter(Sale.day>=a,Sale.day<=b,SaleLine.qty>0)
    if location_id is not None:
        sq=sq.filter(Sale.location_id==location_id)
    for pid,qty in sq.group_by(SaleLine.product_id):
        agg[key(pid)]["sold"] += qty or 0
    for pid,qty in sq.filter(SaleLine.discount>0).group_by(SaleLine.product_id):
        agg[key(pid)]["discounted"] += qty or 0
    wq=db.query(StockMove.product_id,func.sum(StockMove.qty)).filter(StockMove.kind=="writeoff",StockMove.day>=a,StockMove.day<=b)
    if location_id is not None:
        wq=wq.filter(StockMove.location_id==location_id)
    for pid,qty in wq.group_by(StockMove.product_id):
        agg[key(pid)]["waste"] += max(0.,-(qty or 0))
    observed_query=db.query(DailySales.product_id,DailySales.location_id,DailySales.day).filter(DailySales.day>=a,DailySales.day<=b)
    censored_query=db.query(StockoutDay.product_id,StockoutDay.location_id,StockoutDay.day).filter(StockoutDay.day>=a,StockoutDay.day<=b)
    if location_id is not None:
        observed_query=observed_query.filter(DailySales.location_id==location_id)
        censored_query=censored_query.filter(StockoutDay.location_id==location_id)
    else:
        sale_locs=[r.id for r in db.query(Location).filter(Location.type.in_(("salon","online")))]
        observed_query=observed_query.filter(DailySales.location_id.in_(sale_locs))
        censored_query=censored_query.filter(StockoutDay.location_id.in_(sale_locs))
    observed=set(observed_query)
    censored=set(censored_query)
    for pid,_,_ in observed|censored:
        agg[key(pid)]["days"]+=1
    for pid,_,_ in censored:
        agg[key(pid)]["stockouts"]+=1
    pq=db.query(PurchaseOrderLine.product_id,PurchaseOrderLine.ordered_qty,PurchaseOrderLine.calc).join(PurchaseOrder).filter(
        PurchaseOrder.order_date>=a,PurchaseOrder.order_date<=b,PurchaseOrder.status.in_(("approved","sent","confirmed","in_transit","received","closed")))
    if location_id is not None:
        pq=pq.filter(PurchaseOrder.location_id==location_id)
    for pid,qty,calc in pq:
        alpha=(calc or {}).get("alpha")
        if qty>0 and isinstance(alpha,(float,int)) and 0<=alpha<=1:
            agg[key(pid)]["alpha_sum"] += qty*alpha
            agg[key(pid)]["alpha_weight"] += qty
    turns={r["key"]:r for r in turnover(db,a,b,group_by,location_id)["rows"]}
    acc={r["key"]:r for r in accuracy(db,a,b,group_by,location_id)["rows"]}
    def pct(n,d):
        return round(n/d*100,2) if d>0 else None
    def output(label,v):
        return {"key":label,"sold_qty":round(v["sold"],2),"discounted_qty":round(v["discounted"],2),
                "written_off_qty":round(v["waste"],2),"waste_flow_pct":pct(v["waste"],v["sold"]+v["waste"]),
                "observed_sku_days":v["days"],"stockout_days":v["stockouts"],
                "availability_proxy_pct":pct(v["days"]-v["stockouts"],v["days"]),
                "planned_alpha_pct":pct(v["alpha_sum"],v["alpha_weight"]),
                "turnover_days":turns.get(label,{}).get("turnover_days"),
                "bias_pct":acc.get(label,{}).get("bias_pct"),"wape_pct":acc.get(label,{}).get("wape_pct")}
    rows=[output(k,agg[k]) for k in sorted(set(agg)|set(turns)|set(acc))]
    return {"title":f"Качество планирования {a:%d.%m.%Y}–{b:%d.%m.%Y}",
            "columns":[("key","Группа" if group_by=="group" else "Товар"),("sold_qty","Продано, ед."),
                       ("discounted_qty","Продано со скидкой, ед."),("written_off_qty","Списано, ед."),
                       ("waste_flow_pct","Списания / (продажи + списания), %"),("observed_sku_days","Наблюдаемые товаро-дни"),
                       ("stockout_days","Дни дефицита по товарам"),("availability_proxy_pct","Без отметки дефицита, %"),
                       ("planned_alpha_pct","Целевой α заказов, %"),("turnover_days","Запас в днях продаж"),
                       ("bias_pct","Смещение прогноза, %"),("wape_pct","WAPE, %")],
            "rows":rows,"totals":{},
            "note":"Продажи — положительные строки (до возвратов). Показатели только по зарегистрированным операциям; без отметки дефицита ≠ service level/fill rate (утраченный спрос неизвестен). Доля списания — поток за период, не судьба когорты партии. Скидка не означает спасение от списания. Количество сопоставимо только в одной единице; α — цель, а не измеренный факт. Нет знаменателя или данных прогноза — нет метрики."}


REPORTS = {"sales": sales, "writeoffs": writeoffs, "turnover": turnover, "accuracy": accuracy, "abcxyz": abcxyz,
           "purchases": purchases, "planning_quality": planning_quality, "calibration": calibration}
TITLES = {"sales": "Продажи", "writeoffs": "Списания", "turnover": "Оборачиваемость", "accuracy": "Точность прогноза",
          "abcxyz": "ABC/XYZ-анализ", "purchases": "Закупки", "planning_quality": "Качество планирования", "calibration": "Калибровка квантилей"}
