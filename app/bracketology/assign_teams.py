
import sqlite3

from br_db import DB_PATH

REGIONS = ["East", "West", "South", "Midwest"]


def assign_team():
    connection = sqlite3.connect(DB_PATH)

    try:
        # Select an existing draft edition.
        editions = connection.execute("""
            SELECT edition_id, edition_name, format_id
            FROM bracket_editions
            WHERE status = 'draft'
            ORDER BY edition_id
        """).fetchall()

        if not editions:
            print("No draft editions found.")
            return

        print("\nAvailable draft editions:")
        for edition_id, name, format_id in editions:
            print(f"{edition_id}: {name}")

        try:
            edition_id = int(input("Edition ID: "))
        except ValueError:
            print("Please enter a valid numeric edition ID.")
            return

        edition = connection.execute("""
            SELECT format_id, status
            FROM bracket_editions
            WHERE edition_id = ?
        """, (edition_id,)).fetchone()

        if edition is None or edition[1] != "draft":
            print("That edition doesn't exist or isn't a draft.")
            return

        format_id = edition[0]

        # Find the team.
        team_name = input("Team name: ").strip()

        team = connection.execute("""
            SELECT team_id, team_name
            FROM bracket_teams
            WHERE team_name = ? COLLATE NOCASE
              AND active = 1
        """, (team_name,)).fetchone()

        if team is None:
            print("Team not found. Add it using manage_bracket_teams.py.")
            return

        team_id, official_name = team

        # Choose region and seed.
        print("\nRegions:", ", ".join(REGIONS))
        region_input = input("Region: ").strip().title()

        if region_input not in REGIONS:
            print("Invalid region.")
            return

        try:
            seed = int(input("Seed (1-16): "))
        except ValueError:
            print("Seed must be a number from 1 to 16.")
            return

        if not 1 <= seed <= 16:
            print("Seed must be between 1 and 16.")
            return

        # Find the corresponding first-round bracket slot.
        slot = connection.execute("""
            SELECT slot_id
            FROM bracket_slots
            WHERE format_id = ?
              AND region = ?
              AND round_number = 1
              AND seed = ?
              AND is_opening_round = 0
        """, (format_id, region_input, seed)).fetchone()

        if slot is None:
            print("Couldn't find that bracket position.")
            return

        slot_id = slot[0]

        # Check whether this position already has a team.
        existing = connection.execute("""
            SELECT p.team_id, t.team_name
            FROM bracket_picks p
            LEFT JOIN bracket_teams t ON t.team_id = p.team_id
            WHERE p.edition_id = ?
              AND p.slot_id = ?
        """, (edition_id, slot_id)).fetchone()

        if existing and existing[0] is not None:
            print(f"This position currently contains {existing[1]}.")
            confirm = input("Replace that team? (y/n): ").strip().lower()

            if confirm != "y":
                print("Assignment cancelled.")
                return

        connection.execute("""
            INSERT INTO bracket_picks (
                edition_id, slot_id, team_id, region, seed
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(edition_id, slot_id)
            DO UPDATE SET
                team_id = excluded.team_id,
                region = excluded.region,
                seed = excluded.seed
        """, (edition_id, slot_id, team_id, region_input, seed))

        connection.commit()

        print("\nTeam assigned successfully!")
        print(f"Team: {official_name}")
        print(f"Region: {region_input}")
        print(f"Seed: {seed}")
        print(f"Edition: {edition_id}")
        print(f"Slot: {slot_id}")

        if seed in (14, 15, 16):
            print(
                "Note: This seed is connected to placeholder "
                "opening-round slots. Finalize the tournament "
                "format before publishing."
            )

    finally:
        connection.close()


def list_assignments():
    connection = sqlite3.connect(DB_PATH)

    try:
        editions = connection.execute("""
            SELECT edition_id, edition_name
            FROM bracket_editions
            WHERE status = 'draft'
            ORDER BY edition_id
        """).fetchall()

        if not editions:
            print("No draft editions found.")
            return

        for edition_id, name in editions:
            print(f"\n--- {name} (ID {edition_id}) ---")

            rows = connection.execute("""
                SELECT p.region, p.seed, t.team_name, p.slot_id
                FROM bracket_picks p
                JOIN bracket_teams t ON t.team_id = p.team_id
                WHERE p.edition_id = ?
                  AND p.seed IS NOT NULL
                  AND p.seed BETWEEN 1 AND 16
                ORDER BY
                    CASE p.region
                        WHEN 'East' THEN 1
                        WHEN 'West' THEN 2
                        WHEN 'South' THEN 3
                        WHEN 'Midwest' THEN 4
                        ELSE 5
                    END,
                    p.seed
            """, (edition_id,)).fetchall()

            if not rows:
                print("No teams assigned yet.")
                continue

            for region, seed, team_name, slot_id in rows:
                print(
                    f"{region:8} | #{seed:2} | "
                    f"{team_name} | {slot_id}"
                )

    finally:
        connection.close()


def main():
    while True:
        print("\n--- Bracket Assignment Manager ---")
        print("1. Assign a team")
        print("2. List assignments")
        print("3. Exit")

        choice = input("Choose an option: ").strip()

        if choice == "1":
            assign_team()
        elif choice == "2":
            list_assignments()
        elif choice == "3":
            break
        else:
            print("Invalid choice.")


if __name__ == "__main__":
    main()
