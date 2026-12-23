
from br_db import DB_PATH
import sqlite3

connection = sqlite3.connect(DB_PATH)

tables = connection.execute("""
    SELECT name
    FROM sqlite_master
    WHERE type = 'table'
      AND name NOT LIKE 'sqlite_%'
    ORDER BY name
""").fetchall()

print(f"\nDatabase: {DB_PATH}")
print("\nTables found:")

for (table_name,) in tables:
    print(f"- {table_name}")

connection.close()
