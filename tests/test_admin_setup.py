import os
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


class AdminSetupTests(unittest.TestCase):
    def setUp(self):
        self.database_directory = tempfile.TemporaryDirectory()
        self.database_path = Path(self.database_directory.name) / "database.db"
        self.database_path_patch = patch.object(
            database, "DATABASE_PATH", self.database_path
        )
        self.database_path_patch.start()
        database.initialize_database()

        self.setup_token_patch = patch.dict(
            os.environ, {"NCC_CONNECT_ADMIN_SETUP_TOKEN": ""}
        )
        self.setup_token_patch.start()
        app.config["TESTING"] = True
        self.client = app.test_client()

    def tearDown(self):
        self.setup_token_patch.stop()
        self.database_path_patch.stop()
        self.database_directory.cleanup()

    def test_local_first_admin_setup_still_works_without_a_token(self):
        local = {"REMOTE_ADDR": "127.0.0.1"}

        status = self.client.get(
            "/api/admin/setup-status", environ_base=local
        )
        response = self.client.post(
            "/api/admin/setup",
            json={
                "username": "local-admin",
                "password": "a-strong-local-password",
                "confirm_password": "a-strong-local-password",
            },
            environ_base=local,
        )

        self.assertEqual(status.json, {"setup_required": True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.client.get("/admin_dashboard.html").status_code,
            200
        )

        login = self.client.post(
            "/api/admin/login",
            json={
                "username": "local-admin",
                "password": "a-strong-local-password",
            },
        )
        self.assertEqual(login.status_code, 200)
        self.assertTrue(login.json["success"])

    def test_remote_setup_is_hidden_and_rejected_without_configured_token(self):
        remote = {"REMOTE_ADDR": "203.0.113.8"}

        status = self.client.get(
            "/api/admin/setup-status", environ_base=remote
        )
        response = self.client.post(
            "/api/admin/setup",
            json={
                "username": "remote-admin",
                "password": "a-strong-remote-password",
                "confirm_password": "a-strong-remote-password",
                "setup_token": "guess",
            },
            environ_base=remote,
        )

        self.assertEqual(status.json, {"setup_required": False})
        self.assertEqual(response.status_code, 403)

    def test_remote_setup_requires_token_and_closes_after_admin_creation(self):
        remote = {"REMOTE_ADDR": "203.0.113.8"}
        token = "a-long-test-only-bootstrap-token"

        with patch.dict(
            os.environ, {"NCC_CONNECT_ADMIN_SETUP_TOKEN": token}
        ):
            status = self.client.get(
                "/api/admin/setup-status", environ_base=remote
            )
            denied = self.client.post(
                "/api/admin/setup",
                json={
                    "username": "remote-admin",
                    "password": "a-strong-remote-password",
                    "confirm_password": "a-strong-remote-password",
                    "setup_token": "wrong-token",
                },
                environ_base=remote,
            )
            created = self.client.post(
                "/api/admin/setup",
                json={
                    "username": "remote-admin",
                    "password": "a-strong-remote-password",
                    "confirm_password": "a-strong-remote-password",
                    "setup_token": token,
                },
                environ_base=remote,
            )
            repeated = self.client.post(
                "/api/admin/setup",
                json={
                    "username": "another-admin",
                    "password": "another-strong-password",
                    "confirm_password": "another-strong-password",
                    "setup_token": token,
                },
                environ_base=remote,
            )

        self.assertEqual(status.json, {"setup_required": True})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(created.status_code, 200)
        self.assertEqual(repeated.status_code, 409)


if __name__ == "__main__":
    unittest.main()
