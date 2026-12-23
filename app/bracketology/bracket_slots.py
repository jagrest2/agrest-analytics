
import sqlite3
from br_db import DB_PATH

connection = sqlite3.connect(DB_PATH)

formats = connection.execute("""
    SELECT format_id, name, season, field_size,
           main_bracket_size, opening_round_games
    FROM bracket_formats
""").fetchall()

print("\nTournament formats:")
for row in formats:
    print(row)

print("\nSlots by region and round:")
rows = connection.execute("""
    SELECT region, round_number, COUNT(*)
    FROM bracket_slots
    GROUP BY region, round_number
    ORDER BY round_number, region
""").fetchall()

for row in rows:
    print(row)

connection.close()
