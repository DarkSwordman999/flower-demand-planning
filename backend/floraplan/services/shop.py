"""Интернет-магазин (П-11, С-14): остатки и цены для сайта, заказы с резервированием, предзаказы.
Каналы продаж (Р-4): маркетплейсы и другие сайты работают через тот же API со своим ключом."""
import hashlib
import json
import math
from collections import defaultdict
import re
import secrets
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import appsettings, audit
from ..errors import Conflict, DomainError, NotFound
from ..models import Batch, Location, OnlineOrder, OnlineOrderLine, Product, Reservation, SalesChannel, User
from .sales import record_sale
from .inventory import lock_stock


@dataclass(frozen=True)
class Channel:
    """Кто обращается к API: основной сайт (ключ из настроек) или подключённый канал продаж."""
    id: int | None
    code: str
    name: str
    location_id: int | None = None      # None — место хранения интернет-магазина
    price_factor: float = 1.0

    def order_id(self, external_id: str) -> str:
        """Номер заказа в системе: у каналов — с префиксом кода, чтобы номера разных площадок не совпадали."""
        return external_id if self.id is None else f"{self.code}:{external_id}"


SITE = Channel(None, "site", "Интернет-магазин")
CODE_RE = re.compile(r"^[a-z0-9_-]{2,30}$")


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_key() -> str:
    return "ch_" + secrets.token_urlsafe(24)


def channel_by_key(db: Session, key: str) -> Channel | None:
    c = db.query(SalesChannel).filter(SalesChannel.key_hash == key_hash(key), SalesChannel.active.is_(True)).first()
    return Channel(c.id, c.code, c.name, c.location_id, c.price_factor) if c else None


def channel_location(db: Session, ch: Channel) -> Location:
    loc = db.get(Location, ch.location_id) if ch.location_id else online_location(db)
    if loc is None or not loc.active:
        raise Conflict("Точка канала продаж отключена")
    return loc


def channel_price(p: Product, ch: Channel) -> float:
    return round(p.price * ch.price_factor, 2)


def online_location(db: Session) -> Location:
    loc = (db.query(Location).filter(Location.type == "online", Location.active.is_(True)).order_by(Location.id).first()
           or db.query(Location).filter(Location.type == "warehouse", Location.active.is_(True)).order_by(Location.id).first())
    if loc is None:
        raise DomainError("Не задано место хранения интернет-магазина")
    return loc


def _free_batches(db: Session, product_id: int, location_id: int, fresh_on: date):
    """Партии, годные на дату доставки, по FEFO."""
    return (db.query(Batch).filter(Batch.product_id == product_id, Batch.location_id == location_id,
                                   Batch.expiry_date > fresh_on, Batch.qty - Batch.reserved > 1e-9)
            .populate_existing().order_by(Batch.expiry_date, Batch.id).all())


def free_qty(db: Session, product_id: int, location_id: int, fresh_on: date) -> float:
    v = db.query(func.coalesce(func.sum(Batch.qty - Batch.reserved), 0.0)).filter(
        Batch.product_id == product_id, Batch.location_id == location_id, Batch.expiry_date > fresh_on).scalar()
    return max(0.0, float(v))


def stock(db: Session, ch: Channel = SITE, delivery_date: date | None = None) -> dict:
    loc = channel_location(db, ch)
    today = date.today()
    fresh_on = delivery_date or today
    if fresh_on < today:
        raise DomainError("Дата доставки уже прошла")
    rows = (db.query(Batch.product_id, func.sum(Batch.qty - Batch.reserved))
            .filter(Batch.location_id == loc.id, Batch.expiry_date > fresh_on).group_by(Batch.product_id).all())
    free = {pid: max(0.0, float(q or 0)) for pid, q in rows}
    items = [{"product_id": p.id, "barcode": p.barcode, "name": p.name, "available": free.get(p.id, 0.0),
              "unit": p.unit} for p in db.query(Product).filter(Product.active.is_(True)).order_by(Product.id)]
    return {"updated_at": datetime.now().replace(microsecond=0), "location": loc.name, "delivery_date": fresh_on, "items": items}


def prices(db: Session, ch: Channel = SITE) -> dict:
    return {"updated_at": datetime.now().replace(microsecond=0),
            "items": [{"product_id": p.id, "barcode": p.barcode, "name": p.name, "price": channel_price(p, ch)}
                      for p in db.query(Product).filter(Product.active.is_(True)).order_by(Product.id)]}


def _reserve(db: Session, order: OnlineOrder) -> None:
    lock_stock(db)
    if order.delivery_date < date.today():
        raise Conflict("Дата доставки уже прошла")
    # Полная корзина — один резерв; повторяющиеся товарные строки суммируются.
    short = shortage(db, [(ln.product, ln.qty) for ln in order.lines], order.location_id, order.delivery_date)
    if short:
        raise Conflict("Недостаточно товара для заказа", data={"shortage": short})
    for ln in order.lines:
        left = ln.qty
        for b in _free_batches(db, ln.product_id, order.location_id, order.delivery_date):
            t = min(b.qty - b.reserved, left)
            b.reserved += t
            db.add(Reservation(line_id=ln.id, batch_id=b.id, qty=t))
            left -= t
            if left <= 1e-9:
                break
        if left > 1e-9:
            raise Conflict("Недостаточный резерв; повторите заказ")
        db.flush()
    order.status = "reserved"


def shortage(db: Session, order_lines: list[tuple[Product, float]], location_id: int, on: date) -> list[dict]:
    out = []
    totals = defaultdict(float)
    products = {}
    for p, q in order_lines:
        totals[p.id] += q
        products[p.id] = p
    for pid, q in totals.items():
        p = products[pid]
        free = free_qty(db, p.id, location_id, on)
        if free + 1e-9 < q:
            out.append({"product_id": p.id, "name": p.name, "requested": q, "available": free})
    return out


def _order_key(ch: Channel, external_id: str) -> str:
    if not external_id or external_id != external_id.strip() or any(ord(c) < 32 for c in external_id):
        raise DomainError("Номер заказа должен быть непустым, без управляющих символов и крайних пробелов")
    key = ch.order_id(external_id)
    if len(key) > 100:
        raise DomainError("Номер заказа с префиксом канала длиннее 100 символов")
    return key


def order_for_channel(db: Session, external_id: str, ch: Channel) -> OnlineOrder | None:
    key = _order_key(ch, external_id)
    return db.query(OnlineOrder).filter(OnlineOrder.external_id == key, OnlineOrder.channel_id == ch.id).first()


def _basket(lines) -> dict[int, float]:
    result = defaultdict(list)
    for product_id, qty in lines:
        result[product_id].append(float(qty))
    return {pid: math.fsum(qties) for pid, qties in result.items()}


def _fingerprint(delivery_date: date, basket: dict[int, float], allow_preorder: bool) -> str:
    # Не включаем имя, телефон, адрес и комментарий: они удаляются по сроку хранения.
    payload = {"delivery_date": delivery_date.isoformat(), "basket": sorted(basket.items()),
               "allow_preorder": bool(allow_preorder)}
    return hashlib.sha256(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def _resolve_lines(db: Session, lines: list[dict], *, existing: bool = False) -> list:
    resolved = []
    for ln in lines:
        p = db.get(Product, int(ln["product_id"])) if ln.get("product_id") else None
        barcode = str(ln.get("barcode") or "").strip()
        if barcode:
            other = db.query(Product).filter(Product.barcode == barcode).first()
            if ln.get("product_id") and (p is None or other is None or p.id != other.id):
                raise DomainError("Номер товара и штрихкод указывают на разные товары")
            if p is None:
                p = other
        if p is None or (not existing and not p.active):
            raise NotFound(f"Товар не найден: {ln.get('product_id') or barcode}")
        qty = float(ln["qty"])
        if not math.isfinite(qty) or qty <= 0:
            raise DomainError("Количество должно быть больше нуля")
        resolved.append((p, qty))
    if not resolved:
        raise DomainError("Заказ без позиций")
    try:
        if not all(math.isfinite(q) for q in _basket((p.id, q) for p, q in resolved).values()):
            raise ValueError()
    except (OverflowError, ValueError):
        raise DomainError("Некорректное суммарное количество")
    return resolved


def create_order(db: Session, external_id: str, delivery_date: date, lines: list[dict], customer_name: str = "",
                 phone: str = "", comment: str = "", allow_preorder: bool = False,
                 ch: Channel = SITE) -> tuple[OnlineOrder, bool]:
    lock_stock(db)
    key = _order_key(ch, external_id)
    old = db.query(OnlineOrder).filter(OnlineOrder.external_id == key).first()
    if old is not None and old.channel_id != ch.id:
        # Другой канал не может прочитать или присвоить заказ, даже при совпадении строкового номера.
        raise Conflict("Номер недоступен для этого канала")
    resolved = _resolve_lines(db, lines, existing=old is not None)
    basket = _basket((p.id, q) for p, q in resolved)
    fingerprint = _fingerprint(delivery_date, basket, allow_preorder)
    if old is not None:
        same = old.request_fingerprint == fingerprint if old.request_fingerprint else (
            delivery_date == old.delivery_date and basket == _basket((ln.product_id, ln.qty) for ln in old.lines))
        # До обезличивания защищаем также от случайной подмены покупателя. Не сохраняем хеш его ПДн.
        if old.customer_name != ANONYMIZED:
            same = same and (old.customer_name, old.phone, old.comment) == (customer_name, phone, comment)
        if not same:
            raise Conflict("Номер уже использован для другого содержания заказа")
        return old, False
    if ch.id is None and ":" in external_id:
        raise DomainError("Двоеточие зарезервировано для префиксов каналов продаж")
    if delivery_date < date.today():
        raise DomainError("Дата доставки уже прошла")
    loc = channel_location(db, ch)
    external_id = key
    short = shortage(db, resolved, loc.id, delivery_date)
    if short and not allow_preorder:
        raise Conflict("Недостаточно товара для заказа", data={"shortage": short})
    order = OnlineOrder(external_id=external_id, channel_id=ch.id, request_fingerprint=fingerprint,
                        delivery_date=delivery_date, location_id=loc.id,
                        customer_name=customer_name, phone=phone, comment=comment, status="new")
    db.add(order)
    db.flush()
    for p, q in resolved:
        db.add(OnlineOrderLine(order_id=order.id, product_id=p.id, qty=q, price=channel_price(p, ch)))
    order.total = round(sum(channel_price(p, ch) * q for p, q in resolved), 2)
    db.flush()
    db.refresh(order)
    if short:
        order.status = "preorder"   # товар ещё не поступил: резерв — по приходе (С-14, предзаказ)
    else:
        _reserve(db, order)
    audit.integration(db, "shop", f"{ch.name}: заказ {external_id}: {order.status}, сумма {order.total}")
    db.flush()
    return order, True


def reserve_preorder(db: Session, order: OnlineOrder, user: User) -> OnlineOrder:
    lock_stock(db)
    db.refresh(order)
    if order.status != "preorder":
        raise DomainError("Резервировать можно только предзаказ")
    short = shortage(db, [(ln.product, ln.qty) for ln in order.lines], order.location_id, order.delivery_date)
    if short:
        raise Conflict("Товара для предзаказа пока недостаточно", data={"shortage": short})
    _reserve(db, order)
    audit.log(db, user, "Резерв под предзаказ", "online_order", order.id, order.external_id)
    return order


def reserve_waiting(db: Session, location_id: int, user: User | None = None) -> list[str]:
    """С-14: товар поступил в место хранения (приёмка, перемещение) — предзаказы этого места, которые теперь
    можно собрать, резервируются сами; первыми — с ближайшей датой доставки. Возвращает номера заказов."""
    lock_stock(db)
    done = []
    waiting = (db.query(OnlineOrder).filter(OnlineOrder.status == "preorder", OnlineOrder.location_id == location_id,
                                            OnlineOrder.delivery_date >= date.today())
               .order_by(OnlineOrder.delivery_date, OnlineOrder.id).all())
    for o in waiting:
        if shortage(db, [(ln.product, ln.qty) for ln in o.lines], o.location_id, o.delivery_date):
            continue
        _reserve(db, o)
        db.flush()
        audit.log(db, user, "Резерв под предзаказ при поступлении товара", "online_order", o.id, o.external_id)
        done.append(o.external_id)
    return done


def _release(db: Session, order: OnlineOrder) -> None:
    for ln in order.lines:
        for r in db.query(Reservation).filter(Reservation.line_id == ln.id).all():
            b = db.get(Batch, r.batch_id, populate_existing=True)
            if b is None or b.reserved + 1e-9 < r.qty:
                raise Conflict("Нарушена целостность резерва; требуется сверка")
            b.reserved = max(0.0, b.reserved - r.qty)
            db.delete(r)
            db.flush()


def replan(db: Session, order: OnlineOrder, delivery_date: date, user: User, *,
           allow_preorder: bool = False) -> OnlineOrder:
    """Перенос доставки или замена партий без создания нового заказа/изменения исходной цены.
    Если свежего товара нет и предзаказ не разрешён, транзакция целиком откатывается.
    """
    lock_stock(db)
    db.refresh(order)
    if order.status not in ("reserved", "preorder"):
        raise Conflict("Перепланировать можно только резерв или предзаказ")
    if delivery_date < date.today():
        raise DomainError("Дата доставки уже прошла")
    old_date, old_status = order.delivery_date, order.status
    _release(db, order)
    order.delivery_date = delivery_date
    short = shortage(db, [(ln.product, ln.qty) for ln in order.lines], order.location_id, delivery_date)
    if short and not allow_preorder:
        raise Conflict("Недостаточно свежих партий на новую дату", data={"shortage": short})
    if short:
        order.status = "preorder"
    else:
        _reserve(db, order)
    audit.log(db, user, "Перепланирование доставки и резерва", "online_order", order.id,
              f"{old_date} -> {delivery_date}; {old_status} -> {order.status}")
    db.flush()
    return order


def complete(db: Session, order: OnlineOrder, user: User) -> OnlineOrder:
    lock_stock(db)
    db.refresh(order)
    if order.status != "reserved":
        raise DomainError("Выполнить можно только заказ с резервом")
    # Не выдаём просроченную партию в день доставки или после переноса/задержки.
    date_of_use = max(order.delivery_date, date.today())
    lines, reservations = [], []
    totals = defaultdict(float)
    for ln in order.lines:
        reserved = db.query(Reservation).filter(Reservation.line_id == ln.id).all()
        if not reserved or abs(sum(r.qty for r in reserved) - ln.qty) > 1e-9:
            raise Conflict("Резерв неполный; требуется сверка заказа")
        for r in reserved:
            b = db.get(Batch, r.batch_id, populate_existing=True)
            if (b is None or b.product_id != ln.product_id or b.location_id != order.location_id
                    or r.qty <= 0 or b.expiry_date <= date_of_use):
                raise Conflict("Партия не годна к доставке; перепланируйте доставку и резерв на свежую партию")
            totals[b.id] += r.qty
            if totals[b.id] > min(b.qty, b.reserved) + 1e-9:
                raise Conflict("Недостаточный резерв; требуется сверка заказа")
            lines.append({"product_id": ln.product_id, "qty": r.qty, "price": ln.price, "batch_id": r.batch_id})
            reservations.append(r)
    if not lines:
        raise Conflict("Резерв пуст")
    sale, created = record_sale(db, order.location_id, lines, channel="online", external_id=f"shop:{order.external_id}",
                               user=user, use_reserved=True)
    if not created:
        raise Conflict("Чек уже существует; требуется сверка заказа")
    for r in reservations:
        db.delete(r)
    order.sale_id = sale.id
    order.status = "completed"
    audit.log(db, user, "Онлайн-заказ выполнен", "online_order", order.id, order.external_id)
    return order


def cancel(db: Session, order: OnlineOrder, user: User | None) -> OnlineOrder:
    lock_stock(db)
    db.refresh(order)
    if order.status in ("completed", "cancelled"):
        raise DomainError("Заказ уже закрыт")
    _release(db, order)
    order.status = "cancelled"
    audit.log(db, user, "Онлайн-заказ отменён", "online_order", order.id, order.external_id)
    return order


ANONYMIZED = "(обезличено)"


def anonymize_closed(db: Session, now: datetime | None = None) -> int:
    """Б-1, 152-ФЗ: в выполненных и отменённых онлайн-заказах старше срока хранения стираются имя, телефон
    и комментарий покупателя (там бывает адрес). Состав, суммы и продажи остаются для отчётов и прогноза."""
    days = int(appsettings.get(db, "pd_retention_days"))
    border = (now or datetime.now()) - timedelta(days=days)
    orders = (db.query(OnlineOrder).filter(OnlineOrder.status.in_(("completed", "cancelled")),
                                           OnlineOrder.created_at < border,
                                           (OnlineOrder.customer_name != ANONYMIZED) | (OnlineOrder.phone != "")
                                           | (OnlineOrder.comment != "")).all())
    for o in orders:
        o.customer_name, o.phone, o.comment = ANONYMIZED, "", ""
    if orders:
        audit.log(db, None, "Обезличены персональные данные онлайн-заказов", "online_order", "",
                  f"заказов {len(orders)}, закрытых до {border:%d.%m.%Y}")
    return len(orders)
