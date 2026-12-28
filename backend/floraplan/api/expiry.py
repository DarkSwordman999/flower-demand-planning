"""Контроль сроков реализации: рекомендации по уценке, уценка, партии с истёкшим сроком (П-9, С-12)."""
from fastapi import APIRouter, Depends, Query
from ..request_limits import InputModel
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Batch, User
from ..errors import NotFound
from ..security import check_location, location_scope, require
from ..services import expiry as svc

router = APIRouter(prefix="/api/expiry", tags=["Сроки и уценка"])
staff = require("florist", "storekeeper", "director", "buyer")


@router.get("/recommendations")
def recommendations(location_id: int | None = None, me: User = Depends(staff), db: Session = Depends(get_db)):
    return svc.recommendations(db, location_scope(me, location_id))


@router.get("/expired")
def expired(location_id: int | None = None, me: User = Depends(staff), db: Session = Depends(get_db)):
    return svc.expired(db, location_scope(me, location_id))


class MarkdownItem(InputModel):
    batch_id: int
    discount_pct: float = Field(gt=0, le=100)


class MarkdownIn(InputModel):
    items: list[MarkdownItem] = Field(min_length=1, max_length=100)


@router.post("/markdown", summary="Подтвердить уценку партий")
def markdown(body: MarkdownIn, me: User = Depends(require("florist")), db: Session = Depends(get_db)):
    for item in body.items:
        b = db.get(Batch, item.batch_id)
        if b is None:
            raise NotFound("Партия не найдена")
        check_location(me, b.location_id)
    res = svc.apply(db, [i.model_dump() for i in body.items], me)
    db.commit()
    return res
