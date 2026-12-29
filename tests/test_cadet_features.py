import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_test_database_directory = tempfile.TemporaryDirectory()
_previous_database_path = os.environ.get("NCC_CONNECT_DATABASE")
os.environ["NCC_CONNECT_DATABASE"] = str(
    Path(_test_database_directory.name) / "database.db"
)

import database
from app import app

if _previous_database_path is None:
    os.environ.pop("NCC_CONNECT_DATABASE", None)
else:
    os.environ["NCC_CONNECT_DATABASE"] = _previous_database_path


class CadetFeatureTests(unittest.TestCase):
    def setUp(self):
        self.database_directory = tempfile.TemporaryDirectory()
        self.database_path = Path(self.database_directory.name) / "database.db"
        self.database_path_patch = patch.object(
            database, "DATABASE_PATH", self.database_path
        )
        self.database_path_patch.start()
        database.initialize_database()

        conn = database.get_db_connection()
        conn.execute(
            """
            INSERT INTO cadets (name, email, password_hash, regimental_number,
                               college_verified)
            VALUES ('Cadet One', 'one@example.com', 'unused', 'A-001', 1)
            """
        )
        conn.execute(
            """
            INSERT INTO cadets (name, email, password_hash, regimental_number)
            VALUES ('Cadet Two', 'two@example.com', 'unused', 'A-002')
            """
        )
        conn.commit()
        conn.close()

        app.config["TESTING"] = True
        self.client = app.test_client()

    def tearDown(self):
        self.database_path_patch.stop()
        self.database_directory.cleanup()

    def login_admin(self):
        with self.client.session_transaction() as current_session:
            current_session["admin_id"] = 1

    def login_cadet(self, cadet_id=1):
        with self.client.session_transaction() as current_session:
            current_session["cadet_id"] = cadet_id

    def test_homepage_explore_section_links_to_camps(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<h3>NCC Camps</h3>", response.data)
        self.assertIn(b"View Camps", response.data)
        self.assertNotIn(b"Explore NCC Camps", response.data)
        self.assertIn(b"Admin Login", response.data)
        self.assertNotIn(b"Admin Dashboard", response.data)

    def test_signed_in_admin_can_open_dashboard_from_homepage_navigation(self):
        self.login_admin()

        homepage = self.client.get("/")
        dashboard = self.client.get("/admin_dashboard.html")

        self.assertEqual(homepage.status_code, 200)
        self.assertIn(b"Admin Dashboard", homepage.data)
        self.assertEqual(dashboard.status_code, 200)

    def test_public_updates_endpoints_expose_limited_announcements_and_upcoming_camps(self):
        conn = database.get_db_connection()
        conn.execute(
            "INSERT INTO announcements (title, content) VALUES (?, ?)",
            ("Training Notice", "Bring NCC uniform.")
        )
        conn.execute(
            """
            INSERT INTO camps (name, location, date, start_date, end_date, description)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("Annual Camp", "College Grounds", "2027-01-10",
             "2027-01-10", "2027-01-12", "Annual training")
        )
        conn.commit()
        conn.close()

        announcements = self.client.get("/api/public/announcements")
        camps = self.client.get("/api/public/upcoming-camps")

        self.assertEqual(announcements.status_code, 200)
        self.assertEqual(announcements.json["announcements"][0]["title"], "Training Notice")
        self.assertEqual(camps.status_code, 200)
        self.assertEqual(camps.json["camps"][0]["name"], "Annual Camp")

    def test_announcement_notifications_and_private_cadet_replies(self):
        conn = database.get_db_connection()
        conn.execute(
            "INSERT INTO announcements (title, content) VALUES (?, ?)",
            ("Earlier Notice", "Previously published.")
        )
        conn.commit()
        conn.close()

        self.login_admin()
        published = self.client.post(
            "/api/admin/announcements",
            json={"title": "Training Notice", "content": "Bring NCC uniform."}
        )
        self.assertEqual(published.status_code, 200)

        conn = database.get_db_connection()
        announcement_id = conn.execute(
            "SELECT id FROM announcements WHERE title=?",
            ("Training Notice",)
        ).fetchone()["id"]
        notification_count = conn.execute(
            "SELECT COUNT(*) FROM cadet_announcement_notifications"
        ).fetchone()[0]
        conn.close()
        self.assertEqual(notification_count, 2)

        cadet_one = self.client.application.test_client()
        unauthorized = cadet_one.get("/api/cadet/announcements")
        with cadet_one.session_transaction() as current_session:
            current_session["cadet_id"] = 1
        announcements = cadet_one.get("/api/cadet/announcements")
        announcement = announcements.json["announcements"][0]

        self.assertEqual(unauthorized.status_code, 401)
        self.assertFalse(announcement["is_read"])
        self.assertTrue(announcements.json["announcements"][1]["is_read"])
        self.assertEqual(announcement["my_replies"], [])
        self.assertEqual(
            cadet_one.get("/api/admin/announcement-replies").status_code,
            401
        )
        self.assertEqual(
            cadet_one.post(
                f"/api/cadet/announcements/{announcement_id}/replies",
                json={"content": "   "}
            ).status_code,
            400
        )
        self.assertEqual(
            cadet_one.post(
                f"/api/cadet/announcements/{announcement_id}/replies",
                json={"content": "x" * 2001}
            ).status_code,
            400
        )
        sent_reply = cadet_one.post(
            f"/api/cadet/announcements/{announcement_id}/replies",
            json={"content": "I will attend."}
        )
        self.assertEqual(sent_reply.status_code, 200)
        self.assertEqual(
            cadet_one.put(
                f"/api/cadet/announcements/{announcement_id}/read"
            ).status_code,
            200
        )

        cadet_two = self.client.application.test_client()
        with cadet_two.session_transaction() as current_session:
            current_session["cadet_id"] = 2
        other_cadet_announcement = cadet_two.get(
            "/api/cadet/announcements"
        ).json["announcements"][0]
        self.assertFalse(other_cadet_announcement["is_read"])
        self.assertEqual(other_cadet_announcement["my_replies"], [])

        admin = self.client.application.test_client()
        with admin.session_transaction() as current_session:
            current_session["admin_id"] = 1
        inbox = admin.get("/api/admin/announcement-replies")
        self.assertEqual(inbox.status_code, 200)
        self.assertEqual(inbox.json["unread_count"], 1)
        self.assertEqual(inbox.json["replies"][0]["content"], "I will attend.")
        reply_id = inbox.json["replies"][0]["id"]

        marked_read = admin.put(
            f"/api/admin/announcement-replies/{reply_id}/read"
        )
        updated_inbox = admin.get("/api/admin/announcement-replies")
        self.assertEqual(marked_read.status_code, 200)
        self.assertEqual(updated_inbox.json["unread_count"], 0)

    def test_cadet_can_update_only_own_optional_profile_fields(self):
        self.login_cadet()
        response = self.client.put(
            "/api/cadet/profile",
            json={
                "phone": "+1 555-123-4567",
                "college_course": "BSc",
                "academic_year": "2nd year",
                "email": "changed@example.com",
                "college_verified": False
            }
        )
        profile = self.client.get("/api/cadet/profile")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(profile.json["cadet"]["phone"], "+1 555-123-4567")
        self.assertEqual(profile.json["cadet"]["college_course"], "BSc")
        self.assertEqual(profile.json["cadet"]["academic_year"], "2nd year")
        self.assertEqual(profile.json["cadet"]["email"], "one@example.com")
        self.assertEqual(profile.json["cadet"]["college_verified"], 1)

    def test_profile_update_requires_auth_and_rejects_oversized_fields(self):
        unauthorized = self.client.put(
            "/api/cadet/profile",
            json={"phone": "123", "college_course": "", "academic_year": ""}
        )
        self.login_cadet()
        oversized = self.client.put(
            "/api/cadet/profile",
            json={
                "phone": "1" * 31,
                "college_course": "",
                "academic_year": ""
            }
        )

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(oversized.status_code, 400)

    def test_existing_database_gets_profile_and_parade_certificate_schema(self):
        migration_path = self.database_path.parent / "legacy.db"
        connection = sqlite3.connect(migration_path)
        try:
            connection.executescript("""
                CREATE TABLE admins (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL
                );
                CREATE TABLE cadets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    regimental_number TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE camps (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    location TEXT NOT NULL,
                    date TEXT NOT NULL,
                    start_date TEXT,
                    end_date TEXT,
                    description TEXT
                );
                CREATE TABLE announcements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE camp_registrations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    cadet_id INTEGER NOT NULL,
                    camp_id INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Registered',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)
            connection.commit()
        finally:
            connection.close()

        with patch.object(database, "DATABASE_PATH", migration_path):
            database.initialize_database()
            connection = database.get_db_connection()
            cadet_columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(cadets)")
            }
            tables = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            connection.close()

        self.assertTrue({
            "college_verified", "phone", "college_course", "academic_year"
        }.issubset(cadet_columns))
        self.assertTrue({
            "parades", "parade_attendance", "cadet_certificates"
        }.issubset(tables))
        self.assertTrue({
            "cadet_announcement_notifications", "announcement_replies"
        }.issubset(tables))

    def test_admin_can_schedule_parades_and_record_verified_cadet_roll_call(self):
        self.login_admin()
        invalid_date = self.client.post(
            "/api/admin/parades",
            json={
                "name": "Weekly Parade",
                "location": "College grounds",
                "parade_date": "2026-02-31",
                "notes": ""
            }
        )
        created = self.client.post(
            "/api/admin/parades",
            json={
                "name": "Weekly Parade",
                "location": "College grounds",
                "parade_date": "2026-12-28",
                "notes": "Bring uniform"
            }
        )
        self.assertEqual(invalid_date.status_code, 400)
        self.assertEqual(created.status_code, 200)

        roster = self.client.get("/api/admin/parades/1/attendance")
        cadet_ids = {row["cadet_id"] for row in roster.json["cadets"]}
        self.assertEqual(cadet_ids, {1})

        marked = self.client.put(
            "/api/admin/parades/1/attendance/1",
            json={"status": "Present"}
        )
        unverified = self.client.put(
            "/api/admin/parades/1/attendance/2",
            json={"status": "Present"}
        )
        self.assertEqual(marked.status_code, 200)
        self.assertEqual(unverified.status_code, 404)

        self.login_cadet()
        cadet_parades = self.client.get("/api/cadet/parades")
        self.assertEqual(
            cadet_parades.json["parades"][0]["attendance_status"],
            "Present"
        )

    def test_certificate_progress_is_admin_managed_and_visible_to_own_cadet(self):
        unauthorized = self.client.get("/api/admin/certificates")
        self.assertEqual(unauthorized.status_code, 401)

        self.login_admin()
        defaults = self.client.get("/api/admin/cadets/1/certificates")
        self.assertEqual(
            [item["status"] for item in defaults.json["certificates"]],
            ["Not started", "Not started", "Not started"]
        )
        updated = self.client.put(
            "/api/admin/cadets/1/certificates/B",
            json={"status": "Exam scheduled", "exam_date": "2026-12-30"}
        )
        invalid_status = self.client.put(
            "/api/admin/cadets/1/certificates/A",
            json={"status": [], "exam_date": ""}
        )

        self.assertEqual(updated.status_code, 200)
        self.assertEqual(invalid_status.status_code, 400)
        unverified = self.client.put(
            "/api/admin/cadets/2/certificates/A",
            json={"status": "In progress", "exam_date": ""}
        )
        self.assertEqual(unverified.status_code, 403)
        self.login_cadet()
        cadet_certificates = self.client.get("/api/cadet/certificates")
        certificate_b = next(
            item for item in cadet_certificates.json["certificates"]
            if item["level"] == "B"
        )
        self.assertEqual(certificate_b["status"], "Exam scheduled")
        self.assertEqual(certificate_b["exam_date"], "2026-12-30")


if __name__ == "__main__":
    unittest.main()
