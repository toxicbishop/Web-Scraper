import re

from celery.schedules import crontab, ParseException
from redbeat import RedBeatSchedulerEntry
from redbeat.schedulers import get_redis, ensure_conf
from workers.celery_app import app


def _entry_name(schedule_id: int) -> str:
    return f"schedule:{schedule_id}"


def schedule_cron(schedule):
    fields = {name: getattr(schedule, name) for name in
              ("minute", "hour", "day_of_week", "day_of_month", "month_of_year")}
    # Celery accepts a valid prefix in some range/step expressions.
    for key, value in fields.items():
        atom = r"(?:\d+|[a-zA-Z]{3})" if key in ("day_of_week", "month_of_year") else r"\d+"
        item = rf"(?:{atom}|(?:\*|{atom}-{atom})(?:/\d+)?)"
        if not re.fullmatch(rf"{item}(?:,{item})*", value):
            raise ValueError(f"Invalid cron field: {key}")
    try:
        return crontab(**fields)
    except (ValueError, ParseException) as exc:
        raise ValueError("Invalid cron expression") from exc


def upsert_beat_entry(schedule):
    entry = RedBeatSchedulerEntry(
        name=_entry_name(schedule.id),
        task="workers.tasks.run_scheduled_scrape",
        schedule=schedule_cron(schedule),
        args=[schedule.id, schedule.generation],
        app=app,
    )
    entry.save()


def remove_beat_entry(schedule_id: int):
    try:
        entry = RedBeatSchedulerEntry.from_key(
            f"{app.conf.redbeat_key_prefix}{_entry_name(schedule_id)}", app=app
        )
    except KeyError:
        return  # Already removed. Connection failures must reach the API.
    entry.delete()


def reconcile_schedules():
    """Restore SQL-owned schedules and remove orphaned RedBeat entries."""
    from models.db import SessionLocal, ScheduledScrape

    conf = ensure_conf(app)
    redis = get_redis(app)
    prefix = f"{conf.key_prefix}schedule:"
    with SessionLocal() as db:
        schedules = db.query(ScheduledScrape).filter_by(enabled=True).all()
        expected = {f"{prefix}{s.id}": s for s in schedules}
        for key in redis.zscan_iter(conf.schedule_key, match=f"{prefix}*"):
            name = key[0]
            if name not in expected:
                redis.pipeline().zrem(conf.schedule_key, name).delete(name).execute()
        # Also repair entries whose hash or sorted-set membership disappeared.
        for key, schedule in expected.items():
            try:
                entry = RedBeatSchedulerEntry.from_key(key, app=app)
            except KeyError:
                entry = None
            if (entry is None or entry.args != [schedule.id, schedule.generation]
                    or entry.task != "workers.tasks.run_scheduled_scrape"
                    or entry.schedule != schedule_cron(schedule) or not entry.enabled
                    or redis.zscore(conf.schedule_key, key) is None):
                if entry is None:
                    upsert_beat_entry(schedule)
                else:
                    entry.args = [schedule.id, schedule.generation]
                    entry.task = "workers.tasks.run_scheduled_scrape"
                    entry.schedule = schedule_cron(schedule)
                    entry.enabled = True
                    entry.save()
