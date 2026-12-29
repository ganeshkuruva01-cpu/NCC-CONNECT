import os
import re
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

_test_database_directory = tempfile.TemporaryDirectory()
_previous_database_path = os.environ.get("NCC_CONNECT_DATABASE")
os.environ["NCC_CONNECT_DATABASE"] = str(
    Path(_test_database_directory.name) / "database.db"
)

import app as app_module
import database
from app import app
from werkzeug.security import check_password_hash, generate_password_hash

if _previous_database_path is None:
    os.environ.pop("NCC_CONNECT_DATABASE", None)
else:
    os.environ["NCC_CONNECT_DATABASE"] = _previous_database_path


class AdminPasswordAndEmailTests(unittest.TestCase):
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
            "INSERT INTO admins (username, password_hash) VALUES (?, ?)",
            ("unit-admin", generate_password_hash("original-admin-password"))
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

    def test_admin_login_redirects_to_dashboard(self):
        login_page = self.client.get("/login")
        login = self.client.post(
            "/api/admin/login",
            json={
                "username": "unit-admin",
                "password": "original-admin-password"
            }
        )
        homepage = self.client.get("/")
        dashboard = self.client.get("/admin_dashboard.html")

        self.assertEqual(login_page.status_code, 200)
        self.assertIn(
            b'window.location.href = "/admin_dashboard.html";',
            login_page.data
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(homepage.status_code, 200)
        self.assertIn(b"Admin Dashboard", homepage.data)
        self.assertEqual(dashboard.status_code, 200)

    def test_admin_password_can_be_reset_from_the_cli(self):
        reset = self.client.application.test_cli_runner().invoke(
            args=["reset-admin-password"],
            input=(
                "unit-admin\n"
                "replacement-admin-password\n"
                "replacement-admin-password\n"
            ),
        )
        old_password = self.client.post(
            "/api/admin/login",
            json={
                "username": "unit-admin",
                "password": "original-admin-password",
            },
        )
        new_password = self.client.post(
            "/api/admin/login",
            json={
                "username": "unit-admin",
                "password": "replacement-admin-password",
            },
        )

        self.assertEqual(reset.exit_code, 0, reset.output)
        self.assertEqual(old_password.status_code, 401)
        self.assertEqual(new_password.status_code, 200)

    def test_password_change_requires_admin_and_current_password(self):
        payload = {
            "current_password": "original-admin-password",
            "new_password": "replacement-admin-password",
            "confirm_password": "replacement-admin-password",
        }
        unauthorized = self.client.put("/api/admin/password", json=payload)
        dashboard_unauthorized = self.client.get("/admin_dashboard.html")
        self.login_admin()
        dashboard = self.client.get("/admin_dashboard.html")
        incorrect_current = self.client.put(
            "/api/admin/password",
            json={**payload, "current_password": "wrong-password"}
        )
        short_password = self.client.put(
            "/api/admin/password",
            json={**payload, "new_password": "short", "confirm_password": "short"}
        )
        changed = self.client.put("/api/admin/password", json=payload)

        conn = database.get_db_connection()
        stored_hash = conn.execute(
            "SELECT password_hash FROM admins WHERE id=1"
        ).fetchone()["password_hash"]
        conn.close()

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(dashboard_unauthorized.status_code, 302)
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"adminPasswordForm", dashboard.data)
        self.assertEqual(incorrect_current.status_code, 403)
        self.assertEqual(short_password.status_code, 400)
        self.assertEqual(changed.status_code, 200)
        self.assertTrue(check_password_hash(stored_hash, payload["new_password"]))

    def test_email_subscription_requires_confirmation_and_can_unsubscribe(self):
        sent = []
        with patch.object(app_module, "send_email", side_effect=lambda *args: sent.append(args)):
            response = self.client.post(
                "/api/public/email-subscriptions",
                json={"email": "cadet@example.com"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn("confirm your email", response.json["message"].lower())
        confirmation_link = re.search(r"https?://\S+", sent[0][2]).group(0)
        confirmation_path = urlparse(confirmation_link).path
        confirmed = self.client.get(confirmation_path)
        self.assertEqual(confirmed.status_code, 200)

        conn = database.get_db_connection()
        subscriber = conn.execute(
            "SELECT id, is_confirmed FROM email_subscriptions WHERE email=?",
            ("cadet@example.com",)
        ).fetchone()
        conn.close()
        self.assertEqual(subscriber["is_confirmed"], 1)

        self.login_admin()
        with patch.object(app_module, "send_email") as send_notification:
            published = self.client.post(
                "/api/admin/announcements",
                json={"title": "Training", "content": "Bring your uniform."}
            )
        self.assertEqual(published.status_code, 200)
        send_notification.assert_called_once()
        self.assertIn("Unsubscribe", send_notification.call_args.args[2])

        unsubscribe_link = re.search(
            r"https?://\S+",
            send_notification.call_args.args[2].split("Unsubscribe from NCC Connect email: ")[1]
        ).group(0)
        unsubscribe_path = urlparse(unsubscribe_link).path
        self.assertEqual(self.client.get(unsubscribe_path).status_code, 200)
        unsubscribed = self.client.post(unsubscribe_path)
        self.assertEqual(unsubscribed.status_code, 200)

        conn = database.get_db_connection()
        remaining = conn.execute(
            "SELECT COUNT(*) FROM email_subscriptions"
        ).fetchone()[0]
        conn.close()
        self.assertEqual(remaining, 0)

    def test_email_subscription_requests_are_rate_limited_per_client(self):
        with patch.object(app_module, "send_email"):
            responses = [
                self.client.post(
                    "/api/public/email-subscriptions",
                    json={"email": f"cadet{number}@example.com"}
                )
                for number in range(6)
            ]

        self.assertTrue(all(response.status_code == 200 for response in responses[:5]))
        self.assertEqual(responses[5].status_code, 429)

    def test_scheduled_camp_reminders_send_once_seven_and_one_day_before(self):
        today = date.today()
        conn = database.get_db_connection()
        conn.execute(
            """
            INSERT INTO email_subscriptions
                (email, is_confirmed, confirm_token_hash, expires_at)
            VALUES (?, 1, '', ?)
            """,
            ("cadet@example.com", "2099-01-01T00:00:00+00:00")
        )
        for offset, name in ((1, "Tomorrow camp"), (7, "Next week camp")):
            camp_date = (today + timedelta(days=offset)).isoformat()
            conn.execute(
                """
                INSERT INTO camps (name, location, date, start_date, end_date)
                VALUES (?, ?, ?, ?, ?)
                """,
                (name, "College Grounds", camp_date, camp_date, camp_date)
            )
        conn.commit()
        conn.close()

        with patch.object(app_module, "send_email") as send_reminder, patch.dict(
            os.environ, {"NCC_CONNECT_PUBLIC_URL": "https://ncc.example"}
        ):
            result = self.client.application.test_cli_runner().invoke(
                args=["send-camp-reminders"]
            )
            again = self.client.application.test_cli_runner().invoke(
                args=["send-camp-reminders"]
            )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(again.exit_code, 0, again.output)
        self.assertEqual(send_reminder.call_count, 2)


if __name__ == "__main__":
    unittest.main()
