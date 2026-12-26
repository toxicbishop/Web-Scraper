import re

from celery.schedules import crontab, ParseException
from redbeat import RedBeatSchedulerEntry
from workers.tasks import app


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
        args=[schedule.id],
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
