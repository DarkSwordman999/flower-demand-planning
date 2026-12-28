"""Read-only externally anchored prefix integrity for business AuditLog."""
import hashlib
import hmac
import json
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AuditLog

FORMAT = "floraplan.audit-log.sha256.v1"
GENESIS = hashlib.sha256(FORMAT.encode("ascii")).digest()


def _canonical(row: AuditLog) -> bytes:
    # Full content is consumed only in memory and never emitted.
    values = [row.id, row.ts.isoformat(timespec="microseconds"), row.user_id,
              row.user_login, row.action, row.entity, row.entity_id, row.details]
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _digest(db: Session, through: int | None = None, *, prefix: bool = False) -> dict:
    state = GENESIS
    count, last = 0, None
    if not prefix or through is not None:
        query = select(AuditLog).order_by(AuditLog.id).execution_options(yield_per=1000, populate_existing=True)
        if prefix:
            query = query.where(AuditLog.id <= through)
        for row in db.scalars(query):
            data = _canonical(row)
            state = hashlib.sha256(state + len(data).to_bytes(8, "big") + data).digest()
            last = row.id
            count += 1
    return {"format": FORMAT, "count": count, "last_id": last, "digest": state.hex()}


def capture(db: Session) -> dict:
    return _digest(db)


def verify(db: Session, anchor: dict) -> bool:
    if not isinstance(anchor, dict) or set(anchor) != {"format", "count", "last_id", "digest"}:
        return False
    count, last, digest = anchor["count"], anchor["last_id"], anchor["digest"]
    if (anchor["format"] != FORMAT or type(count) is not int or count < 0
            or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or (count == 0 and last is not None)
            or (count > 0 and (type(last) is not int or last <= 0))):
        return False
    computed = _digest(db, last, prefix=True)
    return (computed["count"] == count and computed["last_id"] == last
            and hmac.compare_digest(computed["digest"], digest))
