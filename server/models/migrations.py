"""Ordered, transactional upgrades for the two supported database engines."""
from sqlalchemy import MetaData, inspect, text
from sqlalchemy.schema import CreateTable

from scraper.hosts import stored_host
from uuid import uuid4


def add_missing(conn, changes):
    inspector = inspect(conn)
    for table, column, kind in changes:
        if not any(c["name"] == column for c in inspector.get_columns(table)):
            conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def baseline(conn, metadata):
    metadata.create_all(conn)
    add_missing(conn, [
        ("scraped_pages", "extracted_data", "TEXT"),
        ("scraped_pages", "version_count", "INTEGER NOT NULL DEFAULT 0"),
        ("scraped_pages", "changed_at", "TIMESTAMP"),
        ("scrape_jobs", "mode", "VARCHAR"),
        ("scrape_jobs", "options_json", "TEXT"),
        ("scrape_jobs", "retry_of", "INTEGER"),
        ("scrape_jobs", "webhook_status", "VARCHAR"),
        ("scrape_jobs", "progress", "INTEGER DEFAULT 0"),
        ("job_events", "page_version", "INTEGER"),
        ("scheduled_scrapes", "selectors_json", "TEXT"),
        ("scheduled_scrapes", "max_pages", "INTEGER DEFAULT 10"),
        ("scheduled_scrapes", "max_depth", "INTEGER DEFAULT 1"),
        ("scheduled_scrapes", "next_selector", "VARCHAR"),
        ("scheduled_scrapes", "notify_on", "VARCHAR DEFAULT 'off'"),
    ])


def rebuild_sqlite_pages(conn, metadata):
    # SQLite cannot drop a UNIQUE constraint in place. Rebuild within the
    # migration transaction, retaining IDs used by events and revisions.
    old = metadata.tables["scraped_pages"]
    columns = {c["name"] for c in inspect(conn).get_columns(old.name)}
    extra = columns - set(old.columns.keys())
    if extra:
        raise RuntimeError(f"Unexpected page columns. Review before migration: {sorted(extra)}")
    objects = conn.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE tbl_name='scraped_pages' "
        "AND type IN ('index','trigger') AND sql IS NOT NULL"
    ).scalars().all()
    temp = old.to_metadata(MetaData(), name="scraped_pages_migrating")
    conn.execute(CreateTable(temp))
    names = ", ".join(sorted(columns))
    conn.exec_driver_sql(f"INSERT INTO scraped_pages_migrating ({names}) SELECT {names} FROM scraped_pages")
    conn.exec_driver_sql("DROP TABLE scraped_pages")
    conn.exec_driver_sql("ALTER TABLE scraped_pages_migrating RENAME TO scraped_pages")
    for sql in objects:
        conn.exec_driver_sql(sql)


def ownership(conn, metadata):
    add_missing(conn, [(table, "owner_id", "VARCHAR(32) NOT NULL DEFAULT 'primary'")
                       for table in ("scraped_pages", "scrape_jobs", "scheduled_scrapes")])
    inspector = inspect(conn)
    quote = conn.dialect.identifier_preparer.quote
    for index in inspector.get_indexes("scraped_pages"):
        if index["unique"] and index["column_names"] == ["url"] and not index.get("duplicates_constraint"):
            conn.exec_driver_sql("DROP INDEX " + quote(index["name"]))
    for constraint in inspector.get_unique_constraints("scraped_pages"):
        if constraint["column_names"] != ["url"]:
            continue
        if conn.dialect.name == "sqlite":
            rebuild_sqlite_pages(conn, metadata)
            break
        conn.exec_driver_sql("ALTER TABLE scraped_pages DROP CONSTRAINT " + quote(constraint["name"]))


def indexes(conn, metadata):
    inspector = inspect(conn)
    for table in metadata.sorted_tables:
        columns = {c["name"] for c in inspector.get_columns(table.name)}
        for index in table.indexes:
            if set(index.columns.keys()) <= columns:
                index.create(conn, checkfirst=True)


def page_hostnames(conn, metadata):
    add_missing(conn, [("scraped_pages", "hostname", "VARCHAR(253)")])
    if "url" not in {c["name"] for c in inspect(conn).get_columns("scraped_pages")}:
        return  # Very early, title-only records have no host to backfill.
    cursor = None
    while True:
        query = "SELECT id, url FROM scraped_pages WHERE hostname IS NULL AND url IS NOT NULL"
        if cursor is not None:
            query += " AND id > :cursor"
        rows = conn.execute(text(query + " ORDER BY id LIMIT 500"), {"cursor": cursor}).all()
        if not rows:
            break
        conn.execute(text("UPDATE scraped_pages SET hostname = :host WHERE id = :id"),
                     [{"id": row.id, "host": stored_host(row.url)} for row in rows])
        cursor = rows[-1].id
    indexes(conn, metadata)


def recovery_columns(conn, metadata):
    add_missing(conn, [("scrape_jobs", "published_at", "TIMESTAMP"),
                       ("scrape_jobs", "lease_until", "TIMESTAMP"),
                       ("scrape_jobs", "lease_token", "VARCHAR(32)"),
                       ("scrape_jobs", "recovery_count", "INTEGER NOT NULL DEFAULT 0"),
                       ("scheduled_scrapes", "generation", "VARCHAR(32)")])
    ids = conn.execute(text("SELECT id FROM scheduled_scrapes WHERE generation IS NULL")).scalars().all()
    for id in ids:
        conn.execute(text("UPDATE scheduled_scrapes SET generation=:g WHERE id=:id"), {"g": uuid4().hex, "id": id})


def scheduled_run_dedup(conn, metadata):
    add_missing(conn, [("scrape_jobs", "schedule_run_id", "VARCHAR(64)")])
    indexes(conn, metadata)


REVISIONS = (baseline, ownership, indexes, page_hostnames, recovery_columns, scheduled_run_dedup)


def upgrade(engine, metadata):
    with engine.begin() as conn:
        if conn.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            conn.exec_driver_sql("SELECT pg_advisory_xact_lock(814723105)")
        conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS schema_migrations ("
                             "version INTEGER PRIMARY KEY, name VARCHAR NOT NULL, "
                             "applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        applied = conn.exec_driver_sql("SELECT version FROM schema_migrations ORDER BY version").scalars().all()
        if applied != list(range(1, len(applied) + 1)) or len(applied) > len(REVISIONS):
            raise RuntimeError("Incompatible database revision history")
        for version, action in enumerate(REVISIONS, start=1):
            if version > len(applied):
                action(conn, metadata)
                conn.execute(text("INSERT INTO schema_migrations(version, name) VALUES (:v, :n)"),
                             {"v": version, "n": action.__name__})
