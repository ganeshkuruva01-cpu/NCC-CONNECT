import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlparse, parse_qs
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


class CampAttendanceTests(unittest.TestCase):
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
            INSERT INTO cadets (name, email, password_hash, regimental_number)
            VALUES ('Cadet One', 'one@example.com', 'unused', 'A-001')
            """
        )
        conn.execute(
            """
            INSERT INTO cadets (name, email, password_hash, regimental_number)
            VALUES ('Cadet Two', 'two@example.com', 'unused', 'A-002')
            """
        )
        conn.execute(
            """
            INSERT INTO cadets (name, email, password_hash, regimental_number)
            VALUES ('Cadet Three', 'three@example.com', 'unused', 'A-003')
            """
        )
        conn.execute(
            "UPDATE cadets SET college_verified=1 WHERE id=1"
        )
        conn.execute(
            """
            INSERT INTO camps (name, location, date, start_date, end_date)
            VALUES ('Training Camp', 'Kurnool', '2026-12-27',
                    '2026-12-27', '2026-12-28')
            """
        )
        conn.execute(
            "INSERT INTO camp_registrations (cadet_id, camp_id) VALUES (1, 1)"
        )
        conn.execute(
            "INSERT INTO camp_registrations (cadet_id, camp_id) VALUES (2, 1)"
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

    def open_session(self):
        self.login_admin()
        response = self.client.post(
            "/api/admin/camps/1/attendance-sessions"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("<svg", response.json["qr_svg"])
        return parse_qs(urlparse(response.json["checkin_url"]).query)["token"][0]

    def test_checkin_requires_login_verified_membership_and_confirmed_post(self):
        token = self.open_session()
        self.client.get("/api/admin/logout")

        unauthorized = self.client.get(
            "/api/cadet/attendance/check-in",
            query_string={"token": token}
        )
        self.assertEqual(unauthorized.status_code, 401)

        self.login_cadet(cadet_id=2)
        unverified = self.client.get(
            "/api/cadet/attendance/check-in",
            query_string={"token": token}
        )
        self.assertEqual(unverified.status_code, 403)

        self.login_cadet()
        page = self.client.get(
            "/attendance/check-in",
            query_string={"token": token}
        )
        checkin_status = self.client.get(
            "/api/cadet/attendance/check-in",
            query_string={"token": token}
        )
        checked_in = self.client.post(
            "/api/cadet/attendance/check-in",
            json={"token": token}
        )
        duplicate = self.client.post(
            "/api/cadet/attendance/check-in",
            json={"token": token}
        )

        self.assertEqual(page.status_code, 200)
        self.assertEqual(checkin_status.json, {
            "camp_name": "Training Camp",
            "already_checked_in": False
        })
        self.assertEqual(checked_in.status_code, 200)
        self.assertEqual(duplicate.status_code, 409)

        registrations = self.client.get("/api/cadet/my-registrations")
        self.assertIsNotNone(
            registrations.json["registrations"][0]["checked_in_at"]
        )

    def test_admin_can_close_qr_and_manually_mark_only_registered_cadets(self):
        token = self.open_session()
        self.login_admin()

        manual = self.client.post("/api/admin/camps/1/attendance/1")
        duplicate = self.client.post("/api/admin/camps/1/attendance/1")
        unverified = self.client.post("/api/admin/camps/1/attendance/2")
        unregistered = self.client.post("/api/admin/camps/1/attendance/3")
        closed = self.client.post(
            "/api/admin/camps/1/attendance-sessions/close"
        )

        self.login_cadet()
        expired_qr = self.client.get(
            "/api/cadet/attendance/check-in",
            query_string={"token": token}
        )

        self.assertEqual(manual.status_code, 200)
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(unverified.status_code, 403)
        self.assertEqual(unregistered.status_code, 404)
        self.assertEqual(closed.status_code, 200)
        self.assertEqual(expired_qr.status_code, 404)

    def test_opening_new_session_invalidates_previous_qr(self):
        old_token = self.open_session()
        self.login_admin()
        new_session = self.client.post(
            "/api/admin/camps/1/attendance-sessions"
        )
        new_token = parse_qs(
            urlparse(new_session.json["checkin_url"]).query
        )["token"][0]
        self.login_cadet()

        old_status = self.client.get(
            "/api/cadet/attendance/check-in",
            query_string={"token": old_token}
        )
        new_status = self.client.get(
            "/api/cadet/attendance/check-in",
            query_string={"token": new_token}
        )

        self.assertEqual(old_status.status_code, 404)
        self.assertEqual(new_status.status_code, 200)

    def test_only_admin_can_verify_a_cadet_for_college_attendance(self):
        unauthorized = self.client.post(
            "/api/admin/cadets/2/college-verification",
            json={"verified": True}
        )
        self.assertEqual(unauthorized.status_code, 401)

        self.login_admin()
        verified = self.client.post(
            "/api/admin/cadets/2/college-verification",
            json={"verified": True}
        )
        cadets = self.client.get("/api/admin/cadets")

        self.assertEqual(verified.status_code, 200)
        cadet = next(item for item in cadets.json if item["id"] == 2)
        self.assertEqual(cadet["college_verified"], 1)


if __name__ == "__main__":
    unittest.main()
