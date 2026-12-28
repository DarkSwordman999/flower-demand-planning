"""Интернет-магазин: методы для сайта (И-1, ключ X-API-Key) и обработка заказов менеджером.
Тем же API пользуются подключённые каналы продаж (Р-4) — каждый со своим ключом."""
import hmac
from datetime import date

from fastapi import APIRouter, Depends, Query, Header, HTTPException
from ..request_limits import InputModel
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, joinedload

from .. import audit
from ..db import get_db
from ..errors import NotFound
from ..models import ONLINE_STATUSES, OnlineOrder, OnlineOrderLine, User
from ..config import get_settings
from ..security import check_location, location_scope, require
from ..services import shop

router = APIRouter(tags=["Интернет-магазин"])
managers = require("shop_manager")


def site(x_api_key: str | None = Header(default=None), db: Session = Depends(get_db)) -> shop.Channel:
    """Ключ X-API-Key: основной сайт (FLORAPLAN_SHOP_API_KEY) или канал продаж из «Администрирование → Каналы»."""
    if x_api_key:
        if get_settings().shop_api_key and hmac.compare_digest(x_api_key, get_settings().shop_api_key):
            return shop.SITE
        ch = shop.channel_by_key(db, x_api_key)
        if ch is not None:
            return ch
    raise HTTPException(401, "Неверный ключ API")


@router.get("/api/shop/stock", summary="Остатки, доступные для продажи на сайте или в канале")
def stock(delivery_date: date | None = None, ch: shop.Channel = Depends(site), db: Session = Depends(get_db)):
    return shop.stock(db, ch, delivery_date)


@router.get("/api/shop/prices", summary="Цены для сайта или канала")
def prices(ch: shop.Channel = Depends(site), db: Session = Depends(get_db)):
    return shop.prices(db, ch)


class ShopLine(InputModel):
    product_id: int | None = None
    barcode: str | None = None
    qty: float = Field(gt=0, allow_inf_nan=False)


class ShopOrderIn(InputModel):
    id: str = Field(min_length=1, max_length=100, description="номер заказа на сайте")
    delivery_date: date
    customer_name: str = Field(default="", max_length=200)
    phone: str = Field(default="", max_length=50)
    comment: str = Field(default="", max_length=2000)
    allow_preorder: bool = False
    lines: list[ShopLine] = Field(min_length=1, max_length=100)


def mask_phone(phone: str) -> str:
    """Телефон для ролей без доступа к персональным данным: видны только первые и последние 2 символа."""
    if len(phone) <= 6:
        return "*" * len(phone)
    return phone[:2] + "*" * (len(phone) - 4) + phone[-2:]


def order_out(o: OnlineOrder, show_pd: bool) -> dict:
    phone = o.phone if show_pd else mask_phone(o.phone)
    name = o.customer_name if show_pd else ("".join(word[0] + ". " for word in o.customer_name.split()).strip())
    return {"id": o.id, "external_id": o.external_id, "created_at": o.created_at, "delivery_date": o.delivery_date,
            "channel": o.channel.name if o.channel else "Интернет-магазин",
            "customer_name": name, "phone": phone, "status": o.status,
            "status_name": ONLINE_STATUSES[o.status], "total": o.total, "comment": o.comment if show_pd else "", "sale_id": o.sale_id,
            "lines": [{"id": ln.id, "product_id": ln.product_id, "product": ln.product.name, "qty": ln.qty, "price": ln.price}
                      for ln in o.lines]}


@router.post("/api/shop/orders", summary="Передать заказ с сайта (резервирует товар; повтор номера не дублирует)")
def create(body: ShopOrderIn, ch: shop.Channel = Depends(site), db: Session = Depends(get_db)):
    o, created = shop.create_order(db, body.id, body.delivery_date, [ln.model_dump() for ln in body.lines],
                                   body.customer_name, body.phone, body.comment, body.allow_preorder, ch)
    db.commit()
    return {"order_id": o.id, "status": o.status, "status_name": ONLINE_STATUSES[o.status], "created": created,
            "total": o.total}


@router.get("/api/shop/orders/{external_id}", summary="Статус заказа для сайта")
def status(external_id: str, ch: shop.Channel = Depends(site), db: Session = Depends(get_db)):
    o = shop.order_for_channel(db, external_id, ch)
    if o is None:
        raise NotFound("Заказ не найден")
    return {"order_id": o.id, "status": o.status, "status_name": ONLINE_STATUSES[o.status]}


# ------------------------------------------------------------ рабочее место менеджера интернет-магазина
def _load(db: Session, oid: int, me: User) -> OnlineOrder:
    o = db.get(OnlineOrder, oid, options=[joinedload(OnlineOrder.lines).joinedload(OnlineOrderLine.product)])
    if o is None:
        raise NotFound("Заказ не найден")
    check_location(me, o.location_id)
    return o


@router.get("/api/online-orders")
def orders(status: str = "", date_from: date | None = None, date_to: date | None = None,
           limit: int = Query(100, ge=1, le=100), offset: int = Query(0, ge=0, le=100000),
           me: User = Depends(require("shop_manager", "director", "florist")), db: Session = Depends(get_db)):
    q = db.query(OnlineOrder).options(joinedload(OnlineOrder.lines).joinedload(OnlineOrderLine.product))
    loc = location_scope(me)
    if loc is not None:
        q = q.filter(OnlineOrder.location_id == loc)
    if status:
        q = q.filter(OnlineOrder.status == status)
    if date_from:
        q = q.filter(OnlineOrder.delivery_date >= date_from)
    if date_to:
        q = q.filter(OnlineOrder.delivery_date <= date_to)
    show = me.role in ("shop_manager", "admin")
    return [order_out(o, show) for o in q.order_by(OnlineOrder.delivery_date, OnlineOrder.id).offset(offset).limit(limit).all()]


@router.post("/api/online-orders/{oid}/reserve")
def reserve(oid: int, me: User = Depends(managers), db: Session = Depends(get_db)):
    o = shop.reserve_preorder(db, _load(db, oid, me), me)
    db.commit()
    return order_out(o, True)


class ReplanIn(InputModel):
    delivery_date: date
    allow_preorder: bool = False


@router.post("/api/online-orders/{oid}/replan", summary="Перенести доставку и атомарно заменить резерв")
def replan(oid: int, body: ReplanIn, me: User = Depends(managers), db: Session = Depends(get_db)):
    o = shop.replan(db, _load(db, oid, me), body.delivery_date, me, allow_preorder=body.allow_preorder)
    db.commit()
    return order_out(o, True)


@router.post("/api/online-orders/{oid}/complete")
def complete(oid: int, me: User = Depends(managers), db: Session = Depends(get_db)):
    o = shop.complete(db, _load(db, oid, me), me)
    db.commit()
    return order_out(o, True)


@router.post("/api/online-orders/{oid}/cancel")
def cancel(oid: int, me: User = Depends(managers), db: Session = Depends(get_db)):
    o = shop.cancel(db, _load(db, oid, me), me)
    db.commit()
    return order_out(o, True)


class ManualOrderIn(ShopOrderIn):
    pass


@router.post("/api/online-orders")
def create_manual(body: ManualOrderIn, me: User = Depends(require("shop_manager", "florist")),
                  db: Session = Depends(get_db)):
    """Предзаказ или заказ, принятый по телефону или в салоне."""
    check_location(me, shop.channel_location(db, shop.SITE).id)
    o, _ = shop.create_order(db, body.id, body.delivery_date, [ln.model_dump() for ln in body.lines],
                             body.customer_name, body.phone, body.comment, body.allow_preorder)
    audit.log(db, me, "Принят заказ покупателя", "online_order", o.id, o.external_id)
    db.commit()
    return order_out(_load(db, o.id, me), me.role in ("shop_manager", "admin"))
