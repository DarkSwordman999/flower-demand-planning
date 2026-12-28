"""Планировщик задач (ПР 7-8, компонент scheduler): прогноз в 03:00 (С-6), чеки «1С» ежечасно (С-5),
погода, выгрузка остатков на сайт (С-14), резервная копия (Н-1)."""
import logging
from time import perf_counter
from datetime import datetime

import httpx
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from . import appsettings, audit, db
from .config import get_settings
from .operational_logging import configure_logging, emit

log = logging.getLogger("floraplan.scheduler")


def _job(name: str, mode: str = "immediate"):
    def wrap(fn):
        def run():
            begun = perf_counter()
            s = db.session(mode)
            try:
                msg = fn(s)
                if msg:
                    audit.integration(s, "scheduler", f"{name}: {msg}")
                s.commit()
                emit("job.completed", component="scheduler", job=fn.__name__,
                     duration_ms=round((perf_counter() - begun) * 1000, 3))
            except Exception as e:  # задача не должна ронять планировщик
                s.rollback()
                emit("job.failed", level=logging.ERROR, component="scheduler", job=fn.__name__,
                     error_type=type(e).__name__, duration_ms=round((perf_counter() - begun) * 1000, 3))
                try:
                    audit.integration(s, "scheduler", f"{name}: ошибка {type(e).__name__}", status="error")
                    s.commit()
                except Exception as audit_error:
                    s.rollback()
                    emit("job.audit_failed", level=logging.ERROR, component="scheduler", job=fn.__name__,
                         error_type=type(audit_error).__name__)
            finally:
                s.close()
        run.__name__ = name
        return run
    return wrap


@_job("прогноз спроса", mode="deferred")
def job_forecast(s):
    from .services import forecasting
    r = forecasting.run(s, trigger="schedule")
    return f"{r.status}: {r.message}"


@_job("чеки 1С из папки обмена")
def job_onec(s):
    from .services import onec
    r = onec.import_folder(s)
    return f"файлов {r['files']}, чеков {r['created']}" if r["files"] else ""


@_job("погода")
def job_weather(s):
    from .services import weather
    return str(weather.fetch(s))


@_job("остатки на сайт")
def job_shop_push(s):
    url = get_settings().shop_webhook_url
    if not url:
        return ""
    from .services import shop
    data = {"stock": shop.stock(s), "prices": shop.prices(s)}
    r = httpx.post(url, json=data, timeout=20, headers={"X-API-Key": get_settings().shop_api_key})
    r.raise_for_status()
    return f"передано позиций {len(data['stock']['items'])}"


@_job("обезличивание персональных данных")
def job_anonymize(s):
    from .services import shop
    n = shop.anonymize_closed(s)
    return f"обезличено заказов: {n}" if n else ""


@_job("резервная копия")
def job_backup(s):
    from .services import backup
    return f"создана {backup.make().name}"


def _forecast_hour() -> int:
    with db.session() as s:
        return int(appsettings.get(s, "forecast_hour"))


def sync_forecast_hour(sched) -> None:
    """Час расчёта меняют в «Администрирование → Параметры»: расписание подстраивается без перезапуска
    (и в отдельном процессе-планировщике, который не знает о запросах к API)."""
    try:
        hour = _forecast_hour()
    except Exception as e:  # БД недоступна — проверим в следующий раз
        emit("job.failed", level=logging.ERROR, component="scheduler", job="sync_forecast_hour",
             error_type=type(e).__name__)
        return
    job = sched.get_job("forecast")
    current = next((str(f) for f in getattr(job.trigger, "fields", []) if f.name == "hour"), None) if job else None
    if job is not None and current != str(hour):
        job.reschedule(CronTrigger(hour=hour, minute=0, timezone=get_settings().timezone))
        log.info("расчёт прогноза перенесён на %02d:00", hour)


def _add_jobs(sched) -> None:
    hour = _forecast_hour()
    tz = get_settings().timezone
    sched.add_job(job_forecast, CronTrigger(hour=hour, minute=0, timezone=tz), id="forecast", coalesce=True,
                  misfire_grace_time=6 * 3600)
    sched.add_job(sync_forecast_hour, IntervalTrigger(minutes=10), args=[sched], id="settings")
    sched.add_job(job_onec, IntervalTrigger(hours=1), id="onec", next_run_time=datetime.now())
    sched.add_job(job_weather, IntervalTrigger(hours=6), id="weather", next_run_time=datetime.now())
    sched.add_job(job_shop_push, IntervalTrigger(minutes=15), id="shop")
    sched.add_job(job_anonymize, CronTrigger(hour=1, minute=30, timezone=tz), id="anonymize", coalesce=True,
                  misfire_grace_time=6 * 3600)
    sched.add_job(job_backup, CronTrigger(hour=2, minute=0, timezone=tz), id="backup", coalesce=True,
                  misfire_grace_time=6 * 3600)


def start(paused: bool = False) -> BackgroundScheduler:
    """Планировщик внутри веб-сервера (однопользовательская установка, Windows-версия)."""
    configure_logging()
    sched = BackgroundScheduler(timezone=get_settings().timezone)
    _add_jobs(sched)
    sched.start(paused=paused)
    return sched


def run_forever() -> None:
    """Отдельный процесс-планировщик (docker-compose, сервис scheduler)."""
    configure_logging()
    sched = BlockingScheduler(timezone=get_settings().timezone)
    _add_jobs(sched)
    emit("service.started", component="scheduler")
    try:
        sched.start()
    finally:
        if get_settings().forecast_reuse_pool:
            from .services.warm_pool import pool
            pool.shutdown()
