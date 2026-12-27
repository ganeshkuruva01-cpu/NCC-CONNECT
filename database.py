import os
import sqlite3
from pathlib import Path


DATABASE_PATH = Path(
    os.environ.get(
        "NCC_CONNECT_DATABASE",
        Path(__file__).resolve().with_name("database.db")
    )
)


def get_db_connection():
    connection = sqlite3.connect(DATABASE_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database():
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH)
    try:
        with connection:
            connection.executescript("""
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
            """)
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
            connection.execute("""
                UPDATE camps
                SET start_date = COALESCE(start_date, date),
                    end_date = COALESCE(end_date, date)
                WHERE start_date IS NULL OR end_date IS NULL
            """)
    finally:
        connection.close()


initialize_database()
