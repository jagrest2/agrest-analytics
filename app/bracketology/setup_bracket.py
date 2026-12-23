
import sqlite3
import json

from br_db import DB_PATH


REGIONS = ["East", "West", "South", "Midwest"]

# Standard 16-seed first-round pairings.
SEED_MATCHUPS = [
    (1, 16),
    (8, 9),
    (5, 12),
    (4, 13),
    (6, 11),
    (3, 14),
    (7, 10),
    (2, 15),
]

# Development placeholders only. Replace these assignments
# when the official 2027 bracket structure is confirmed.
OPENING_SEEDS = [16, 15, 14]

FORMAT_NAME = "NCAA Men's Tournament"
SEASON = 2027


def add_slot(connection, format_id, slot_id, region,
             round_number, seed, game_number, position,
             feeds_into=None, feeds_position=None,
             is_opening=False):

    connection.execute("""
        INSERT OR IGNORE INTO bracket_slots (
            slot_id, format_id, region, round_number, seed,
            game_number, slot_position, feeds_into_slot_id,
            feeds_into_position, is_opening_round
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        slot_id, format_id, region, round_number, seed,
        game_number, position, feeds_into,
        feeds_position, int(is_opening)
    ))


def setup_format():
    connection = sqlite3.connect(DB_PATH)
    connection.execute("PRAGMA foreign_keys = ON")

    try:
        with connection:
            rules = {
                "regions": REGIONS,
                "main_bracket_size": 64,
                "opening_round_games": 12,
                "opening_seeds": OPENING_SEEDS,
                "opening_assignments_are_placeholders": True,
                "seed_matchups": SEED_MATCHUPS,
            }

            connection.execute("""
                INSERT OR IGNORE INTO bracket_formats (
                    name, season, field_size, main_bracket_size,
                    opening_round_games, rules_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                FORMAT_NAME,
                SEASON,
                76,
                64,
                12,
                json.dumps(rules),
            ))

            format_id = connection.execute("""
                SELECT format_id
                FROM bracket_formats
                WHERE name = ? AND season = ?
            """, (FORMAT_NAME, SEASON)).fetchone()[0]

            # Generate the four regional brackets.
            for region in REGIONS:

                # Round 1: 8 games, 16 team positions per region.
                for game, (seed_a, seed_b) in enumerate(
                    SEED_MATCHUPS, start=1
                ):
                    for position, seed in enumerate(
                        (seed_a, seed_b), start=1
                    ):
                        next_game = (game + 1) // 2
                        next_position = 1 if game % 2 else 2

                        add_slot(
                            connection, format_id,
                            f"{region.lower()}_r1_g{game}_p{position}",
                            region, 1, seed, game, position,
                            f"{region.lower()}_r2_g{next_game}_p{next_position}",
                            next_position,
                        )

                # Regional rounds 2 through 4.
                # Games per region: 4, 2, 1.
                for round_number, game_count in [
                    (2, 4), (3, 2), (4, 1)
                ]:
                    for game in range(1, game_count + 1):
                        for position in (1, 2):

                            feeds_into = None
                            feeds_position = None

                            if round_number < 4:
                                next_game = (game + 1) // 2
                                next_position = (
                                    1 if game % 2 else 2
                                )
                                feeds_into = (
                                    f"{region.lower()}_r"
                                    f"{round_number + 1}_g"
                                    f"{next_game}_p{next_position}"
                                )
                                feeds_position = next_position

                            else:
                                # Regional champions enter the
                                # configured Final Four slots.
                                semifinal = (
                                    1 if region in ("East", "West")
                                    else 2
                                )
                                semifinal_position = (
                                    1 if region in ("East", "South")
                                    else 2
                                )
                                feeds_into = (
                                    f"final_four_g{semifinal}_"
                                    f"p{semifinal_position}"
                                )
                                feeds_position = semifinal_position

                            add_slot(
                                connection, format_id,
                                f"{region.lower()}_r{round_number}_"
                                f"g{game}_p{position}",
                                region, round_number, None,
                                game, position, feeds_into,
                                feeds_position,
                            )

            # Opening Round: 12 games, 24 team positions.
            # Three placeholder games per region.
            for region in REGIONS:
                for game, target_seed in enumerate(
                    OPENING_SEEDS, start=1
                ):
                    target_slot = (
                        f"{region.lower()}_r1_g"
                        f"{next(i for i, pair in enumerate(SEED_MATCHUPS, 1) if target_seed in pair)}"
                        f"_p{1 if SEED_MATCHUPS[next(i for i, pair in enumerate(SEED_MATCHUPS, 1) if target_seed in pair)-1][0] == target_seed else 2}"
                    )

                    for position in (1, 2):
                        add_slot(
                            connection, format_id,
                            f"{region.lower()}_opening_g"
                            f"{game}_p{position}",
                            region, 0, target_seed, game, position,
                            target_slot, 1, True,
                        )

            # Final Four: two semifinals.
            for game in (1, 2):
                for position in (1, 2):
                    championship_position = 1 if game == 1 else 2
                    add_slot(
                        connection, format_id,
                        f"final_four_g{game}_p{position}",
                        "Final Four", 5, None, game, position,
                        f"championship_g1_p{championship_position}",
                        championship_position,
                    )

            # National championship.
            for position in (1, 2):
                add_slot(
                    connection, format_id,
                    f"championship_g1_p{position}",
                    "Championship", 6, None, 1, position,
                    "champion", 1,
                )

            # Tournament winner.
            add_slot(
                connection, format_id, "champion",
                "Champion", 7, None, 1, 1,
            )

        total = connection.execute("""
            SELECT COUNT(*)
            FROM bracket_slots
            WHERE format_id = ?
        """, (format_id,)).fetchone()[0]

        opening = connection.execute("""
            SELECT COUNT(*)
            FROM bracket_slots
            WHERE format_id = ? AND is_opening_round = 1
        """, (format_id,)).fetchone()[0]

        print("Tournament format configured successfully!")
        print(f"Format ID: {format_id}")
        print(f"Season: {SEASON}")
        print(f"Total bracket positions: {total}")
        print(f"Opening Round entry positions: {opening}")

    finally:
        connection.close()


if __name__ == "__main__":
    setup_format()
