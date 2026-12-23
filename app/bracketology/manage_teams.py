
import sqlite3

from br_db import DB_PATH


def add_team():
    team_name = input("Enter team name: ").strip()

    if not team_name:
        print("Team name cannot be empty.")
        return

    abbreviation = input(
        "Enter abbreviation (optional): "
    ).strip().upper() or None

    connection = sqlite3.connect(DB_PATH)

    try:
        existing = connection.execute("""
            SELECT team_id, team_name
            FROM bracket_teams
            WHERE team_name = ? COLLATE NOCASE
        """, (team_name,)).fetchone()

        if existing:
            print(
                f"Team already exists: {existing[1]} "
                f"(ID: {existing[0]})"
            )
            return

        connection.execute("""
            INSERT INTO bracket_teams (
                team_name,
                abbreviation
            )
            VALUES (?, ?)
        """, (team_name, abbreviation))

        connection.commit()

        print(f"Added {team_name} successfully!")

    finally:
        connection.close()


def list_teams():
    connection = sqlite3.connect(DB_PATH)

    try:
        teams = connection.execute("""
            SELECT team_id, team_name, abbreviation
            FROM bracket_teams
            WHERE active = 1
            ORDER BY team_name
        """).fetchall()

        print(f"\nActive teams: {len(teams)}")

        for team_id, name, abbreviation in teams:
            print(
                f"{team_id}: {name} "
                f"({abbreviation or 'No abbreviation'})"
            )

    finally:
        connection.close()


def main():
    while True:
        print("\n--- Bracket Team Manager ---")
        print("1. Add a team")
        print("2. List teams")
        print("3. Exit")

        choice = input("Choose an option: ").strip()

        if choice == "1":
            add_team()
        elif choice == "2":
            list_teams()
        elif choice == "3":
            print("Goodbye!")
            break
        else:
            print("Invalid option. Choose 1, 2, or 3.")


if __name__ == "__main__":
    main()
