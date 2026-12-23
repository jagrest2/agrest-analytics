
import sqlite3

from br_db import DB_PATH

connection = sqlite3.connect(DB_PATH)

editions = connection.execute("""
    SELECT edition_id, edition_name, publication_date, status
    FROM bracket_editions
    ORDER BY edition_id
""").fetchall()

print("\nBracket editions:")
for edition in editions:
    print(edition)

print("\nPicks in each edition:")
rows = connection.execute("""
    SELECT edition_id, COUNT(*)
    FROM bracket_picks
    GROUP BY edition_id
""").fetchall()

for row in rows:
    print(f"Edition {row[0]}: {row[1]} positions")

connection.close()
