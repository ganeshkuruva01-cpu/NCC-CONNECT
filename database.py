import os
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

import psycopg


DATABASE_PATH = Path(
    os.environ.get(
        "NCC_CONNECT_DATABASE",
        Path(__file__).resolve().with_name("database.db")
    )
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS admins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cadets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL COLLATE NOCASE UNIQUE,
    password_hash TEXT NOT NULL,
    regimental_number TEXT,
    college_verified INTEGER NOT NULL DEFAULT 0,
    phone TEXT NOT NULL DEFAULT '',
    college_course TEXT NOT NULL DEFAULT '',
    academic_year TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS camps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    location TEXT NOT NULL,
    date TEXT NOT NULL,
    start_date TEXT,
    end_date TEXT,
    description TEXT
);

CREATE TABLE IF NOT EXISTS announcements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS cadet_announcement_notifications (
    cadet_id INTEGER NOT NULL,
    announcement_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    read_at TEXT,
    PRIMARY KEY (cadet_id, announcement_id),
    FOREIGN KEY(cadet_id) REFERENCES cadets(id) ON DELETE CASCADE,
    FOREIGN KEY(announcement_id)
        REFERENCES announcements(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS announcement_replies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    announcement_id INTEGER NOT NULL,
    cadet_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    admin_read_at TEXT,
    FOREIGN KEY(announcement_id)
        REFERENCES announcements(id) ON DELETE CASCADE,
    FOREIGN KEY(cadet_id) REFERENCES cadets(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS announcement_replies_admin_inbox
    ON announcement_replies(admin_read_at, created_at);

CREATE TABLE IF NOT EXISTS email_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL COLLATE NOCASE UNIQUE,
    is_confirmed INTEGER NOT NULL DEFAULT 0,
    confirm_token_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS email_subscription_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    requester_hash TEXT NOT NULL,
    requested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS camp_registrations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cadet_id INTEGER NOT NULL,
    camp_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'Registered',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(cadet_id, camp_id),
    FOREIGN KEY(cadet_id) REFERENCES cadets(id) ON DELETE CASCADE,
    FOREIGN KEY(camp_id) REFERENCES camps(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS attendance_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camp_id INTEGER NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    opened_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    closed_at TEXT,
    FOREIGN KEY(camp_id) REFERENCES camps(id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX IF NOT EXISTS one_open_attendance_session_per_camp
    ON attendance_sessions(camp_id)
    WHERE closed_at IS NULL;

CREATE TABLE IF NOT EXISTS camp_attendance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camp_id INTEGER NOT NULL,
    cadet_id INTEGER NOT NULL,
    checked_in_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    method TEXT NOT NULL CHECK(method IN ('qr', 'manual')),
    UNIQUE(camp_id, cadet_id),
    FOREIGN KEY(camp_id) REFERENCES camps(id) ON DELETE CASCADE,
    FOREIGN KEY(cadet_id) REFERENCES cadets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS camp_reminder_deliveries (
    camp_id INTEGER NOT NULL,
    subscription_id INTEGER NOT NULL,
    days_before INTEGER NOT NULL CHECK(days_before IN (1, 7)),
    sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(camp_id, subscription_id, days_before),
    FOREIGN KEY(camp_id) REFERENCES camps(id) ON DELETE CASCADE,
    FOREIGN KEY(subscription_id)
        REFERENCES email_subscriptions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS parades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    location TEXT NOT NULL,
    parade_date TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS parade_attendance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    parade_id INTEGER NOT NULL,
    cadet_id INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('Present', 'Absent')),
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(parade_id, cadet_id),
    FOREIGN KEY(parade_id) REFERENCES parades(id) ON DELETE CASCADE,
    FOREIGN KEY(cadet_id) REFERENCES cadets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS cadet_certificates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cadet_id INTEGER NOT NULL,
    level TEXT NOT NULL CHECK(level IN ('A', 'B', 'C')),
    status TEXT NOT NULL CHECK(status IN (
        'Not started', 'In progress', 'Exam scheduled',
        'Passed', 'Not passed'
    )),
    exam_date TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(cadet_id, level),
    FOREIGN KEY(cadet_id) REFERENCES cadets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS camp_reminder_deliveries (
    camp_id INTEGER NOT NULL,
    subscription_id INTEGER NOT NULL,
    days_before INTEGER NOT NULL CHECK(days_before IN (1, 7)),
    sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(camp_id, subscription_id, days_before),
    FOREIGN KEY(camp_id) REFERENCES camps(id) ON DELETE CASCADE,
    FOREIGN KEY(subscription_id)
        REFERENCES email_subscriptions(id) ON DELETE CASCADE
);
"""


class HybridRow:
    def __init__(self, names, values):
        self._names = names
        self._values = tuple(
            value.isoformat(sep=" ") if isinstance(value, datetime)
            else value.isoformat() if isinstance(value, date)
            else value
            for value in values
        )
        self._mapping = dict(zip(names, self._values))

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return self._mapping[key]

    def __iter__(self):
        return iter(self._names)

    def __len__(self):
        return len(self._names)

    def keys(self):
        return self._mapping.keys()


def _postgres_url():
    url = os.environ.get("DATABASE_URL", "").strip()
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    return url


def _postgres_sql(statement):
    statement = statement.replace("BEGIN IMMEDIATE", "BEGIN")
    statement = re.sub(
        r"([A-Za-z_][A-Za-z0-9_.]*)\s+COLLATE\s+NOCASE",
        r"LOWER(\1)",
        statement,
        flags=re.IGNORECASE
    )
    statement = re.sub(r"\bLIKE\b", "ILIKE", statement, flags=re.IGNORECASE)
    statement = re.sub(
        r"\bCURRENT_TIMESTAMP\b",
        "CURRENT_TIMESTAMP::text",
        statement,
        flags=re.IGNORECASE
    )
    return statement.replace("?", "%s")


class PostgresCursor:
    def __init__(self, cursor):
        self._cursor = cursor

    def execute(self, statement, parameters=None):
        try:
            begin_statement = statement.strip().upper()
            if begin_statement == "BEGIN":
                return self
            if begin_statement == "BEGIN IMMEDIATE":
                self._cursor.execute(
                    "SELECT pg_advisory_xact_lock(726192044)", None
                )
                return self
            self._cursor.execute(_postgres_sql(statement), parameters)
        except psycopg.IntegrityError as error:
            raise sqlite3.IntegrityError(str(error)) from error
        except psycopg.Error as error:
            raise sqlite3.Error(str(error)) from error
        return self

    @property
    def rowcount(self):
        return self._cursor.rowcount

    def _row(self, values):
        if values is None:
            return None
        names = [column.name for column in self._cursor.description]
        return HybridRow(names, values)

    def fetchone(self):
        return self._row(self._cursor.fetchone())

    def fetchall(self):
        return [self._row(row) for row in self._cursor.fetchall()]

    def close(self):
        self._cursor.close()

    def __iter__(self):
        return self

    def __next__(self):
        row = self.fetchone()
        if row is None:
            raise StopIteration
        return row


class PostgresConnection:
    def __init__(self, connection):
        self._connection = connection

    def execute(self, statement, parameters=None):
        return PostgresCursor(self._connection.cursor()).execute(
            statement, parameters
        )

    def cursor(self):
        return PostgresCursor(self._connection.cursor())

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()

    def __enter__(self):
        self._connection.__enter__()
        return self

    def __exit__(self, exception_type, exception, traceback):
        return self._connection.__exit__(exception_type, exception, traceback)


def _postgres_connection():
    import psycopg

    return PostgresConnection(psycopg.connect(_postgres_url()))


def _postgres_schema_sql():
    return SCHEMA_SQL.replace(
        "INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY"
    ).replace(
        " TEXT NOT NULL COLLATE NOCASE UNIQUE", " TEXT NOT NULL UNIQUE"
    ).replace(
        "DEFAULT CURRENT_TIMESTAMP", "DEFAULT (CURRENT_TIMESTAMP::text)"
    )


def get_db_connection():
    if _postgres_url():
        return _postgres_connection()

    connection = sqlite3.connect(DATABASE_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _initialize_sqlite_database():
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH)
    try:
        with connection:
            connection.executescript(SCHEMA_SQL)
            camp_columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(camps)")
            }
            if "start_date" not in camp_columns:
                connection.execute("ALTER TABLE camps ADD COLUMN start_date TEXT")
            if "end_date" not in camp_columns:
                connection.execute("ALTER TABLE camps ADD COLUMN end_date TEXT")
            cadet_columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(cadets)")
            }
            if "college_verified" not in cadet_columns:
                connection.execute(
                    "ALTER TABLE cadets ADD COLUMN college_verified "
                    "INTEGER NOT NULL DEFAULT 0"
                )
            for column in ("phone", "college_course", "academic_year"):
                if column not in cadet_columns:
                    connection.execute(
                        f"ALTER TABLE cadets ADD COLUMN {column} "
                        "TEXT NOT NULL DEFAULT ''"
                    )
            connection.execute("""
                UPDATE camps
                SET start_date = COALESCE(start_date, date),
                    end_date = COALESCE(end_date, date)
                WHERE start_date IS NULL OR end_date IS NULL
            """)
    finally:
        connection.close()


def _initialize_postgres_database():
    connection = _postgres_connection()
    try:
        for statement in _postgres_schema_sql().split(";"):
            if statement.strip():
                connection.execute(statement)

        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS cadets_email_lower_unique "
            "ON cadets (LOWER(email))"
        )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS email_subscriptions_email_lower_unique "
            "ON email_subscriptions (LOWER(email))"
        )

        for table, columns in (
            ("camps", ("start_date", "end_date")),
            ("cadets", ("college_verified", "phone", "college_course",
                        "academic_year")),
        ):
            existing_columns = {
                row["column_name"]
                for row in connection.execute(
                    """
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = ?
                    """,
                    (table,)
                )
            }
            for column in columns:
                if column not in existing_columns:
                    if column == "college_verified":
                        definition = "INTEGER NOT NULL DEFAULT 0"
                    elif table == "cadets":
                        definition = "TEXT NOT NULL DEFAULT ''"
                    else:
                        definition = "TEXT"
                    connection.execute(
                        f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
                    )

        connection.execute("""
            UPDATE camps
            SET start_date = COALESCE(start_date, date),
                end_date = COALESCE(end_date, date)
            WHERE start_date IS NULL OR end_date IS NULL
        """)
        connection.commit()
    finally:
        connection.close()


def initialize_database():
    database_url = _postgres_url()
    if database_url:
        _initialize_postgres_database()
    else:
        if os.environ.get("RENDER") == "true":
            raise RuntimeError(
                "DATABASE_URL is required on Render to use persistent storage"
            )
        _initialize_sqlite_database()


initialize_database()
