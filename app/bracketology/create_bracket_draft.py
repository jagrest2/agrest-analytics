
import sqlite3
from datetime import date

from br_db import DB_PATH


def create_draft():
    connection = sqlite3.connect(DB_PATH)

    try:
        connection.execute("PRAGMA foreign_keys = ON")

        # Find the tournament format we already configured.
        tournament = connection.execute("""
            SELECT format_id
            FROM bracket_formats
            WHERE season = 2027
            LIMIT 1
        """).fetchone()

        if tournament is None:
            raise ValueError(
                "2027 tournament format not found. "
                "Run setup_bracket_format.py first."
            )

        format_id = tournament[0]

        # Reuse an existing draft if this script was already run.
        edition = connection.execute("""
            SELECT edition_id
            FROM bracket_editions
            WHERE format_id = ?
              AND edition_name = ?
              AND status = 'draft'
            LIMIT 1
        """, (format_id, "Initial 2027 Predictions")).fetchone()

        if edition is None:
            cursor = connection.execute("""
                INSERT INTO bracket_editions (
                    format_id,
                    edition_name,
                    publication_date,
                    status
                )
                VALUES (?, ?, ?, 'draft')
            """, (
                format_id,
                "Initial 2027 Predictions",
                date.today().isoformat()
            ))

            edition_id = cursor.lastrowid
        else:
            edition_id = edition[0]

        # Create an empty pick for every bracket position.
        slots = connection.execute("""
            SELECT slot_id, region, seed
            FROM bracket_slots
            WHERE format_id = ?
        """, (format_id,)).fetchall()

        for slot_id, region, seed in slots:
            connection.execute("""
                INSERT OR IGNORE INTO bracket_picks (
                    edition_id,
                    slot_id,
                    team_id,
                    region,
                    seed
                )
                VALUES (?, ?, NULL, ?, ?)
            """, (edition_id, slot_id, region, seed))

        connection.commit()

        print("Draft edition ready!")
        print(f"Edition ID: {edition_id}")
        print("Edition name: Initial 2027 Predictions")
        print(f"Bracket positions: {len(slots)}")
        print("Status: draft")

    finally:
        connection.close()


if __name__ == "__main__":
    create_draft()
