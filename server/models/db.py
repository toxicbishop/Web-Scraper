from datetime import datetime, timezone
from sqlalchemy import Column, Integer, String, Text, DateTime, Boolean, UniqueConstraint, create_engine, Index
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from uuid import uuid4
import os
from dotenv import load_dotenv
from scraper.hosts import stored_host

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://scraper:scraper@localhost:5432/scraperdb")

if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg2://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://", 1)

if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
else:
    engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_timeout=3, connect_args={"connect_timeout": 3})
SessionLocal = sessionmaker(bind=engine)


def utcnow():
    """Existing SQLite and PostgreSQL columns store UTC without an offset."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


PRIMARY = "primary"


class Account(Base):
    __tablename__ = "accounts"

    id = Column(String(32), primary_key=True, default=lambda: uuid4().hex)
    username = Column(String(80), unique=True, nullable=False)
    password_hash = Column(String, nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)
    session_version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class Owned:
    owner_id = Column(String(32), nullable=False, default=PRIMARY)


class ScrapedPage(Owned, Base):
    __tablename__ = "scraped_pages"
    __table_args__ = (Index("uq_page_owner_url", "owner_id", "url", unique=True),
                      Index("ix_page_owner_recent", "owner_id", "status", "scraped_at", "id"),
                      Index("ix_page_owner_changes", "owner_id", "status", "changed_at", "id"),
                      Index("ix_page_owner_hash", "owner_id", "content_hash"),
                      Index("ix_page_owner_host", "owner_id", "hostname"),
                      Index("ix_page_owner_export", "owner_id", "status", "id"),
                      {"sqlite_autoincrement": True})

    id = Column(Integer, primary_key=True, index=True)
    url = Column(String, nullable=False)
    hostname = Column(String(253), default=lambda ctx: stored_host(ctx.get_current_parameters()["url"]))
    title = Column(String)
    content = Column(Text)
    content_hash = Column(String(64), index=True)
    extracted_data = Column(Text, nullable=True)
    status = Column(String, default="pending")
    scraped_at = Column(DateTime, default=utcnow)
    last_seen_at = Column(DateTime, default=utcnow)
    version_count = Column(Integer, nullable=False, default=0, server_default="0")
    changed_at = Column(DateTime, nullable=True)


class PageVersion(Base):
    __tablename__ = "page_versions"
    __table_args__ = (UniqueConstraint("page_id", "number"),)

    id = Column(Integer, primary_key=True)
    page_id = Column(Integer, nullable=False)
    number = Column(Integer, nullable=False)
    job_id = Column(Integer, index=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    title = Column(String)
    content = Column(Text)
    content_hash = Column(String(64))
    extracted_data = Column(Text)


class ScrapeJob(Owned, Base):
    __tablename__ = "scrape_jobs"
    __table_args__ = (Index("ix_job_owner_recent", "owner_id", "created_at", "id"),
                      Index("ix_job_owner_status", "owner_id", "status", "created_at", "id"),
                      Index("uq_job_schedule_run", "schedule_run_id", unique=True))

    id = Column(Integer, primary_key=True, index=True)
    celery_task_id = Column(String, unique=True)
    schedule_run_id = Column(String(64))
    published_at = Column(DateTime)
    lease_until = Column(DateTime)
    lease_token = Column(String(32))
    recovery_count = Column(Integer, nullable=False, default=0, server_default="0")
    url = Column(String, nullable=False)
    mode = Column(String, default="static")
    status = Column(String, default="queued")
    created_at = Column(DateTime, default=utcnow)
    finished_at = Column(DateTime, nullable=True)
    error = Column(Text, nullable=True)
    options_json = Column(Text, nullable=True)
    retry_of = Column(Integer, nullable=True)
    webhook_status = Column(String, nullable=True)
    progress = Column(Integer, default=0)


class JobEvent(Base):
    __tablename__ = "job_events"
    __table_args__ = (Index("ix_event_job_recent", "job_id", "id"), Index("ix_event_page", "page_id"))

    id = Column(Integer, primary_key=True)
    job_id = Column(Integer, index=True, nullable=False)
    created_at = Column(DateTime, default=utcnow)
    status = Column(String, nullable=False)
    message = Column(Text, nullable=False)
    progress = Column(Integer, nullable=False)
    page_id = Column(Integer, nullable=True)
    page_hash = Column(String(64), nullable=True)
    page_version = Column(Integer, nullable=True)


class ScheduledScrape(Owned, Base):
    """
    A recurring scrape job. Mirrors a RedBeat entry (same id used as the
    RedBeat entry name: 'schedule:{id}') so the DB row and the live Beat
    schedule stay in sync. SQL owns the schedule and RedBeat fires it.
    """
    __tablename__ = "scheduled_scrapes"
    __table_args__ = (Index("ix_schedule_owner_enabled", "owner_id", "enabled"),)

    id = Column(Integer, primary_key=True, index=True)
    generation = Column(String(32), nullable=False, default=lambda: uuid4().hex)
    url = Column(String, nullable=False)
    mode = Column(String, default="static")

    # cron fields, celery.schedules.crontab syntax (e.g. "*/15" for every 15 min)
    minute = Column(String, default="*")
    hour = Column(String, default="*")
    day_of_week = Column(String, default="*")
    day_of_month = Column(String, default="*")
    month_of_year = Column(String, default="*")

    feed_selector = Column(String, default="body")
    item_selector = Column(String, nullable=True)
    detail_wait_selector = Column(String, default="h1")
    max_scrolls = Column(Integer, default=10)
    max_items = Column(Integer, default=10)
    selectors_json = Column(Text, nullable=True)
    max_pages = Column(Integer, default=10)
    max_depth = Column(Integer, default=1)
    next_selector = Column(String)
    notify_on = Column(String, default="off")

    enabled = Column(Boolean, default=True)
    created_at = Column(DateTime, default=utcnow)
    last_triggered_at = Column(DateTime, nullable=True)


def init_db():
    from models.migrations import upgrade
    upgrade(engine, Base.metadata)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
