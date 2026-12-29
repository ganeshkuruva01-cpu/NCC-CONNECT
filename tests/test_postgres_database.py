import unittest
from unittest.mock import patch

import database
from database import (
    HybridRow, PostgresCursor, _postgres_schema_sql, _postgres_sql
)


class PostgresDatabaseTests(unittest.TestCase):
    def test_sqlite_queries_are_translated_for_postgres(self):
        statement = _postgres_sql(
            "BEGIN IMMEDIATE; SELECT * FROM cadets "
            "WHERE name LIKE ? ORDER BY cadets.name COLLATE NOCASE"
        )

        self.assertEqual(
            statement,
            "BEGIN; SELECT * FROM cadets "
            "WHERE name ILIKE %s ORDER BY LOWER(cadets.name)"
        )
        self.assertEqual(
            _postgres_sql("UPDATE parades SET updated_at=CURRENT_TIMESTAMP"),
            "UPDATE parades SET updated_at=CURRENT_TIMESTAMP::text"
        )

    def test_postgres_schema_uses_supported_ids_and_email_constraints(self):
        schema = _postgres_schema_sql()

        self.assertIn("id SERIAL PRIMARY KEY", schema)
        self.assertNotIn("AUTOINCREMENT", schema)
        self.assertNotIn("COLLATE NOCASE", schema)
        self.assertIn("DEFAULT (CURRENT_TIMESTAMP::text)", schema)

    def test_postgres_rows_support_mapping_and_positional_access(self):
        row = HybridRow(("id", "name"), (4, "Cadet"))

        self.assertEqual(row["name"], "Cadet")
        self.assertEqual(row[0], 4)
        self.assertEqual(dict(row), {"id": 4, "name": "Cadet"})

    def test_begin_immediate_uses_a_transaction_scoped_postgres_lock(self):
        class FakeCursor:
            def __init__(self):
                self.statements = []

            def execute(self, statement, parameters):
                self.statements.append((statement, parameters))

        cursor = FakeCursor()
        PostgresCursor(cursor).execute("BEGIN IMMEDIATE")

        self.assertEqual(
            cursor.statements,
            [("SELECT pg_advisory_xact_lock(726192044)", None)]
        )

    def test_render_requires_a_persistent_database_url(self):
        with patch.dict(
            "os.environ",
            {"RENDER": "true", "DATABASE_URL": ""},
        ):
            with self.assertRaisesRegex(RuntimeError, "DATABASE_URL"):
                database.initialize_database()


if __name__ == "__main__":
    unittest.main()
