from datetime import datetime, timezone
from sqlalchemy import Column, Integer, String, Text, DateTime, Boolean, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker
import os
from dotenv import load_dotenv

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


class ScrapedPage(Base):
    __tablename__ = "scraped_pages"

    id = Column(Integer, primary_key=True, index=True)
    url = Column(String, unique=True, nullable=False)
    title = Column(String)
    content = Column(Text)
    content_hash = Column(String(64), index=True)
    extracted_data = Column(Text, nullable=True)
    status = Column(String, default="pending")
    scraped_at = Column(DateTime, default=utcnow)
    last_seen_at = Column(DateTime, default=utcnow)


class ScrapeJob(Base):
    __tablename__ = "scrape_jobs"

    id = Column(Integer, primary_key=True, index=True)
    celery_task_id = Column(String, unique=True)
    url = Column(String, nullable=False)
    mode = Column(String, default="static")
    status = Column(String, default="queued")
    created_at = Column(DateTime, default=utcnow)
    finished_at = Column(DateTime, nullable=True)
    error = Column(Text, nullable=True)
    options_json = Column(Text, nullable=True)
    retry_of = Column(Integer, nullable=True)
    progress = Column(Integer, default=0)


class JobEvent(Base):
    __tablename__ = "job_events"

    id = Column(Integer, primary_key=True)
    job_id = Column(Integer, index=True, nullable=False)
    created_at = Column(DateTime, default=utcnow)
    status = Column(String, nullable=False)
    message = Column(Text, nullable=False)
    progress = Column(Integer, nullable=False)
    page_id = Column(Integer, nullable=True)
    page_hash = Column(String(64), nullable=True)


class ScheduledScrape(Base):
    """
    A recurring scrape job. Mirrors a RedBeat entry (same id used as the
    RedBeat entry name: 'schedule:{id}') so the DB row and the live Beat
    schedule stay in sync — DB is the source of truth for display,
    RedBeat is the source of truth for actually firing.
    """
    __tablename__ = "scheduled_scrapes"

    id = Column(Integer, primary_key=True, index=True)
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

    enabled = Column(Boolean, default=True)
    created_at = Column(DateTime, default=utcnow)
    last_triggered_at = Column(DateTime, nullable=True)


def _ensure_columns():
    """Add new columns to pre-existing SQLite/Postgres tables without requiring manual migrations."""
    migrations = [
        ("scraped_pages", "extracted_data", "TEXT"),
        ("scrape_jobs", "mode", "VARCHAR"),
        ("scrape_jobs", "options_json", "TEXT"),
        ("scrape_jobs", "retry_of", "INTEGER"),
        ("scrape_jobs", "progress", "INTEGER DEFAULT 0"),
        ("scheduled_scrapes", "selectors_json", "TEXT"),
    ]
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        for table, column, col_type in migrations:
            if table not in existing_tables:
                continue
            cols = {c["name"] for c in inspector.get_columns(table)}
            if column not in cols:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}"))


def init_db():
    Base.metadata.create_all(bind=engine)
    _ensure_columns()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
