
import sqlite3
from pathlib import Path

# Store the database inside the app folder.
APP_DIR = Path(__file__).resolve().parent
DB_PATH = APP_DIR / "bracketology.db"


def initialize_database():
    """Create the Bracketology database and its tables."""

    connection = sqlite3.connect(DB_PATH)

    try:
        connection.execute("PRAGMA foreign_keys = ON")

        connection.executescript("""
        CREATE TABLE IF NOT EXISTS bracket_formats (
            format_id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            season INTEGER NOT NULL,
            field_size INTEGER NOT NULL,
            main_bracket_size INTEGER NOT NULL,
            opening_round_games INTEGER NOT NULL DEFAULT 0,
            rules_json TEXT NOT NULL DEFAULT '{}',
            UNIQUE(name, season)
        );

        CREATE TABLE IF NOT EXISTS bracket_teams (
            team_id INTEGER PRIMARY KEY AUTOINCREMENT,
            team_name TEXT NOT NULL,
            abbreviation TEXT,
            active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS bracket_slots (
            slot_id TEXT NOT NULL,
            format_id INTEGER NOT NULL,
            region TEXT,
            round_number INTEGER NOT NULL,
            seed INTEGER,
            game_number INTEGER,
            slot_position INTEGER NOT NULL,
            feeds_into_slot_id TEXT,
            feeds_into_position INTEGER,
            is_opening_round INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (format_id, slot_id),
            FOREIGN KEY (format_id)
                REFERENCES bracket_formats(format_id)
        );

        CREATE TABLE IF NOT EXISTS bracket_editions (
            edition_id INTEGER PRIMARY KEY AUTOINCREMENT,
            format_id INTEGER NOT NULL,
            edition_name TEXT NOT NULL,
            publication_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'published')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            published_at TEXT,
            FOREIGN KEY (format_id)
                REFERENCES bracket_formats(format_id)
        );

        CREATE TABLE IF NOT EXISTS bracket_picks (
            edition_id INTEGER NOT NULL,
            slot_id TEXT NOT NULL,
            team_id INTEGER,
            region TEXT,
            seed INTEGER,
            bid_type TEXT CHECK (
                bid_type IN ('AQ', 'AL') OR bid_type IS NULL
            ),
            notes TEXT,
            PRIMARY KEY (edition_id, slot_id),
            FOREIGN KEY (edition_id)
                REFERENCES bracket_editions(edition_id),
            FOREIGN KEY (team_id)
                REFERENCES bracket_teams(team_id)
        );

        CREATE INDEX IF NOT EXISTS idx_editions_status
            ON bracket_editions(status, publication_date);

        CREATE INDEX IF NOT EXISTS idx_picks_team
            ON bracket_picks(team_id, edition_id);
        """)

        connection.commit()
        print("Bracketology database initialized successfully!")
        print(f"Database location: {DB_PATH}")

    finally:
        connection.close()


if __name__ == "__main__":
    initialize_database()
