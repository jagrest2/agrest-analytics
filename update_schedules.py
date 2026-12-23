"""
Agrest Analytics: Update college basketball team schedules.

Run from the project root:
    python update_team_schedules.py

Database:
    app/schedules.db

Season IDs use the ending year:
    2027 = 2026-27 season
"""

from datetime import date
import os
import time
import sqlite3
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import pandas as pd
import requests
from requests.exceptions import ConnectionError, Timeout


# ---------------------------------------------------------
# SETTINGS
# ---------------------------------------------------------

PROJECT_DIR = Path(__file__).resolve().parent
DB_PATH = PROJECT_DIR / "app" / "schedules.db"

SEASON = 2027

API_URL = "https://api.collegebasketballdata.com/games"

DATE_RANGES = [
    ("2026-11-01", "2026-12-15"),
    ("2026-12-16", "2027-01-15"),
    ("2027-01-16", "2027-02-15"),
    ("2027-02-16", "2027-04-30"),
]


# ---------------------------------------------------------
# FETCH GAMES
# ---------------------------------------------------------



def fetch_games(season: int) -> pd.DataFrame:
    """Download the season schedule using bulk date-range requests only."""

    api_key = (
        os.getenv("CBB_API_KEY")
        or os.getenv("CBB_DATA_API_KEY")
    )

    if not api_key:
        raise RuntimeError(
            "API key not found. Set CBB_API_KEY or CBB_DATA_API_KEY."
        )

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }

    all_games = []
    request_count = 0

    def make_request(params, description):
        """Make an API request, with retries except for quota errors."""

        for attempt in range(1, 4):
            try:
                nonlocal request_count
                request_count += 1
                response = requests.get(
                    API_URL,
                    headers=headers,
                    params=params,
                    timeout=60,
                )

                # Never retry a monthly quota error.
                if response.status_code == 429:
                    raise RuntimeError(
                        f"API quota/rate limit reached for {description}: "
                        f"{response.text}"
                    )

                response.raise_for_status()

                chunk = response.json()

                if not isinstance(chunk, list):
                    raise RuntimeError(
                        f"Unexpected API response for {description}: "
                        "expected a list."
                    )

                return chunk

            except RuntimeError:
                raise

            except (requests.exceptions.RequestException, ValueError) as exc:
                print(
                    f"Attempt {attempt}/3 failed for "
                    f"{description}: {exc}"
                )

                if attempt < 3:
                    time.sleep(3)
                else:
                    raise RuntimeError(
                        f"Could not retrieve {description}."
                    ) from exc

    def fetch_date_range(start_date, end_date):
        """
        Fetch a date range.
        If the API reaches its 3,000-game response limit,
        automatically divide the range into smaller requests.
        """

        description = f"{start_date} through {end_date}"

        print(f"Fetching {description}...")

        chunk = make_request(
            {
                "season": season,
                "startDateRange": start_date,
                "endDateRange": end_date,
            },
            description,
        )

        print(f"  Retrieved {len(chunk):,} games.")

        # The API returns at most 3,000 games per request.
        # Split a capped range to avoid silently missing games.
        if len(chunk) >= 3000:
            start = pd.Timestamp(start_date)
            end = pd.Timestamp(end_date)

            if start >= end:
                raise RuntimeError(
                    f"Date {start_date} reached the API's "
                    "3,000-game limit and cannot be subdivided."
                )

            midpoint = start + (end - start) // 2
            first_end = midpoint.strftime("%Y-%m-%d")
            second_start = (
                midpoint + pd.Timedelta(days=1)
            ).strftime("%Y-%m-%d")

            print("  Response limit reached. Splitting date range...")

            first_chunk = fetch_date_range(start_date, first_end)
            second_chunk = fetch_date_range(second_start, end_date)

            return first_chunk + second_chunk

        return chunk

    # Three bulk requests instead of hundreds of team requests.
    for start_date, end_date in DATE_RANGES:
        chunk = fetch_date_range(start_date, end_date)
        all_games.extend(chunk)

    if not all_games:
        print("No games returned.")
        return pd.DataFrame()

    games = pd.DataFrame(all_games)

    if "id" not in games.columns:
        raise ValueError(
            f"Game ID column missing. "
            f"Available columns: {games.columns.tolist()}"
        )

    before_deduplication = len(games)

    games = games.drop_duplicates(
        subset=["id"],
        keep="last",
    )

    print("\n========== FETCH SUMMARY ==========")
    print(f"Date-range records: {before_deduplication:,}")
    print(
        f"Duplicate records removed: "
        f"{before_deduplication - len(games):,}"
    )
    print(f"Total unique games: {len(games):,}")
    print("Team-specific requests: 0")
    print(f"Total API requests used: {request_count}")
    print("===================================\n")

    return games




# ---------------------------------------------------------
# NORMALIZE API DATA
# ---------------------------------------------------------

def get_value(row, *possible_names):
    """Get a field while supporting alternative API field names."""

    for name in possible_names:
        if name in row.index:
            value = row[name]

            if not pd.isna(value):
                return value

    return None


def normalize_games(raw_games: pd.DataFrame) -> pd.DataFrame:
    """
    Convert API game records into a consistent structure.

    This function expects one record per game from /games.
    """

    if raw_games.empty:
        return pd.DataFrame()

    normalized = []

    for _, row in raw_games.iterrows():
        game_id = get_value(row, "id", "gameId", "game_id")

        date = get_value(
            row,
            "startDate",
            "startTime",
            "date",
            "gameDate",
        )

        if str(get_value(row, "homeTeam", "home_team")) == "Illinois" and \
            str(get_value(row, "awayTeam", "away_team")) == "Fairleigh Dickinson":
            print("ILLINOIS-FDU API DATE:", repr(date))

        home_team = get_value(
            row,
            "homeTeam",
            "home_team",
        )

        away_team = get_value(
            row,
            "awayTeam",
            "away_team",
        )

        home_score = get_value(
            row,
            "homePoints",
            "homeScore",
            "home_score",
        )

        away_score = get_value(
            row,
            "awayPoints",
            "awayScore",
            "away_score",
        )

        # Some API schemas represent home/away teams as objects.
        if isinstance(home_team, dict):
            home_score = (
                home_score
                if home_score is not None
                else home_team.get("points", home_team.get("score"))
            )
            home_team = home_team.get("name")

        if isinstance(away_team, dict):
            away_score = (
                away_score
                if away_score is not None
                else away_team.get("points", away_team.get("score"))
            )
            away_team = away_team.get("name")

        # Also support schemas that provide teams as simple names.
        # If these fields are missing, skip the record rather than
        # accidentally saving a malformed game.
        if not home_team or not away_team or not date:
            continue

        start_time_tbd = get_value(row, "startTimeTbd")

        # TBD games: preserve the API's calendar date.
        # Confirmed games: convert UTC timestamp to Central Time.
        try:
            if start_time_tbd is True or str(start_time_tbd).lower() == "true":
                game_date = pd.to_datetime(
                    str(date)[:10],
                    format="%Y-%m-%d",
                    errors="coerce"
                )
            else:
                game_date = pd.to_datetime(
                    date,
                    utc=True,
                    errors="coerce"
                )

                if pd.notna(game_date):
                    game_date = game_date.tz_convert("America/Chicago")

            if pd.isna(game_date):
                continue

            game_date = game_date.strftime("%Y-%m-%d")

            if str(get_value(row, "awayTeam", "away_team")) == "Illinois" or \
                str(get_value(row, "homeTeam", "home_team")) == "Illinois":
                print(
                    get_value(row, "awayTeam", "away_team"),
                    "@",
                    get_value(row, "homeTeam", "home_team"),
                    "|",
                    date,
                    "| TBD:",
                    get_value(row, "startTimeTbd")
            )

        except (ValueError, TypeError):
            continue

        home_score = pd.to_numeric(home_score, errors="coerce")
        away_score = pd.to_numeric(away_score, errors="coerce")

        # Determine whether the game has a final score.
        status = str(
            get_value(row, "status", "gameStatus") or ""
        ).lower()

        is_completed = (
            pd.notna(home_score)
            and pd.notna(away_score)
            and (
                status in {"final", "completed", "complete"}
                or status == ""
            )
        )

        if is_completed:
            if home_score > away_score:
                home_result, away_result = "W", "L"
            elif away_score > home_score:
                home_result, away_result = "L", "W"
            else:
                # A tied final score is unusual in college basketball.
                # Leave it unresolved instead of assigning a false result.
                home_result, away_result = None, None
        else:
            home_result, away_result = None, None

        normalized.append({
            "game_id": str(game_id) if game_id is not None else None,
            "season": int(SEASON),
            "date": game_date,
            "home_team": str(home_team),
            "away_team": str(away_team),
            "home_score": (
                int(home_score) if pd.notna(home_score) else None
            ),
            "away_score": (
                int(away_score) if pd.notna(away_score) else None
            ),
            "home_result": home_result,
            "away_result": away_result,
            "completed": int(is_completed and home_result is not None),
            "tournament": get_value(row, "tournament"),
            "gametype": get_value(row, "gametype", "gameType", "game_type"),
            "notes": get_value(row, "notes"),
        })

    games = pd.DataFrame(normalized)

    if games.empty:
        return games

    # Prefer the API game ID for deduplication.
    # Fall back to date and team names when no ID is available.
    games["_dedup_key"] = games.apply(
        lambda row: (
            f"id:{row['game_id']}"
            if row["game_id"]
            else (
                f"fallback:{row['date']}:"
                f"{row['home_team']}:{row['away_team']}"
            )
        ),
        axis=1,
    )

    games = games.drop_duplicates("_dedup_key").drop(
        columns="_dedup_key"
    )

    queens_game = games[games["game_id"] == "374558"]

    print("\nQUEENS-WINTHROP NORMALIZATION CHECK:")
    if not queens_game.empty:
        print(queens_game.to_string(index=False))
    else:
        print("Game 374558 was not found after normalization.")

    return games


# ---------------------------------------------------------
# BUILD TEAM SCHEDULES AND RECORDS
# ---------------------------------------------------------

def build_team_schedules(games: pd.DataFrame) -> pd.DataFrame:
    """Create one schedule row per team per game."""

    if games.empty:
        return pd.DataFrame()

    schedule_rows = []

    for _, game in games.iterrows():
        home_team = game["home_team"]
        away_team = game["away_team"]

        for is_home in (True, False):
            if is_home:
                team = home_team
                opponent = away_team
                team_score = game["home_score"]
                opponent_score = game["away_score"]
                result = game["home_result"]
            else:
                team = away_team
                opponent = home_team
                team_score = game["away_score"]
                opponent_score = game["home_score"]
                result = game["away_result"]

            schedule_rows.append({
                "game_id": game["game_id"],
                "season": int(game["season"]),
                "date": game["date"],
                "team": team,
                "opponent": opponent,
                "result": result,
                "team_score": team_score,
                "opponent_score": opponent_score,
                "team_record": None,
                "location": (
                    "Home" if is_home else "Away"
                ),
                "completed": int(game["completed"]),
                "tournament": game["tournament"],
                "gametype": game["gametype"],
                "notes": game["notes"],
                })

    schedule = pd.DataFrame(schedule_rows)

    # The record displayed is the team's record AFTER that game.
    # Upcoming games don't change the record.
    #
    # If multiple games occur on the same date, this first version
    # orders them by date and game ID. We'll refine same-day ordering
    # if the API provides reliable start times.
    schedule = schedule.sort_values(
        ["team", "date", "game_id"],
        na_position="last",
    ).reset_index(drop=True)

    records = {}

    for index, game in schedule.iterrows():
        team = game["team"]
        wins, losses = records.get(team, (0, 0))

        if game["completed"]:
            if game["result"] == "W":
                wins += 1
            elif game["result"] == "L":
                losses += 1

        records[team] = (wins, losses)

        # Save a record for completed games and future games.
        schedule.at[index, "team_record"] = f"{wins}-{losses}"

    # Display records as text, e.g. 12-4.
    return schedule




# ---------------------------------------------------------
# VALIDATE SCHEDULE DATA
# ---------------------------------------------------------

def validate_schedule_data(
    games: pd.DataFrame,
    schedule: pd.DataFrame,
) -> bool:
    """
    Check game/team row counts, results, scores, duplicate rows,
    and each team's cumulative record.

    Returns True when structural checks pass. Missing scores/results
    for uncompleted games are reported separately and are not errors.
    """

    print("\n" + "=" * 60)
    print("SCHEDULE DATA VALIDATION")
    print("=" * 60)

    errors = []
    warnings = []

    # 1. Basic row counts.
    expected_rows = len(games) * 2
    actual_rows = len(schedule)

    print(f"Games: {len(games):,}")
    print(f"Expected team schedule rows: {expected_rows:,}")
    print(f"Actual team schedule rows:   {actual_rows:,}")

    if actual_rows != expected_rows:
        errors.append(
            f"Expected {expected_rows} team rows but found {actual_rows}."
        )

    # 2. Each game should have exactly two team rows.
    game_key_columns = ["game_id", "date"]
    grouped_game_rows = schedule.groupby(
        game_key_columns,
        dropna=False
    ).size()

    bad_game_groups = grouped_game_rows[grouped_game_rows != 2]

    if len(bad_game_groups):
        errors.append(
            f"{len(bad_game_groups)} games do not have exactly "
            "two team schedule rows."
        )

    print(
        f"Games with exactly two team rows: "
        f"{len(grouped_game_rows) - len(bad_game_groups):,}/"
        f"{len(grouped_game_rows):,}"
    )

    # 3. No duplicate team/game schedule rows.
    duplicate_mask = schedule.duplicated(
        subset=["game_id", "date", "team"],
        keep=False,
    )
    duplicate_rows = int(duplicate_mask.sum())

    print(f"Duplicate team/game rows: {duplicate_rows:,}")

    if duplicate_rows:
        errors.append(
            f"Found {duplicate_rows} duplicate team/game schedule rows."
        )

    # 4. Check that each team's result agrees with the score.
    completed = schedule[schedule["completed"] == 1].copy()
    unresolved_completed = 0

    for _, row in completed.iterrows():
        if pd.isna(row["team_score"]) or pd.isna(row["opponent_score"]):
            unresolved_completed += 1
            continue

        expected_result = (
            "W" if row["team_score"] > row["opponent_score"]
            else "L" if row["team_score"] < row["opponent_score"]
            else None
        )

        if expected_result is None:
            errors.append(
                f"Tied completed score: {row['team']} vs "
                f"{row['opponent']} on {row['date']}."
            )
        elif row["result"] != expected_result:
            errors.append(
                f"Incorrect result for {row['team']} vs "
                f"{row['opponent']} on {row['date']}: "
                f"score implies {expected_result}, stored {row['result']}."
            )

    if unresolved_completed:
        errors.append(
            f"{unresolved_completed} completed team rows have missing scores."
        )

    print(f"Completed team rows checked: {len(completed):,}")

    # 5. Check that the two teams' scores/results mirror each other.
    mirror_errors = 0

    for (game_id, game_date), group in schedule.groupby(
        ["game_id", "date"],
        dropna=False,
    ):
        if len(group) != 2:
            continue

        first = group.iloc[0]
        second = group.iloc[1]

        if first["team"] != second["opponent"]:
            mirror_errors += 1
        if second["team"] != first["opponent"]:
            mirror_errors += 1

        if (
            pd.notna(first["team_score"])
            and pd.notna(second["opponent_score"])
            and first["team_score"] != second["opponent_score"]
        ):
            mirror_errors += 1

        if (
            pd.notna(first["opponent_score"])
            and pd.notna(second["team_score"])
            and first["opponent_score"] != second["team_score"]
        ):
            mirror_errors += 1

        if first["result"] != (
            "W" if second["result"] == "L"
            else "L" if second["result"] == "W"
            else None
        ):
            mirror_errors += 1

    print(f"Home/away mirror errors: {mirror_errors:,}")

    if mirror_errors:
        errors.append(
            f"Found {mirror_errors} mismatches between opposing teams' rows."
        )

    # 6. Recalculate cumulative records in the same order used when
    # building the schedule, then compare them with stored records.
    ordered = schedule.sort_values(
        ["team", "date", "game_id"],
        na_position="last",
    ).reset_index(drop=True)

    records = {}
    record_errors = 0

    for _, row in ordered.iterrows():
        team = row["team"]
        wins, losses = records.get(team, (0, 0))

        if row["completed"] == 1:
            if row["result"] == "W":
                wins += 1
            elif row["result"] == "L":
                losses += 1

        expected_record = f"{wins}-{losses}"

        if str(row["team_record"]) != expected_record:
            record_errors += 1

        records[team] = (wins, losses)

    print(f"Cumulative record mismatches: {record_errors:,}")

    if record_errors:
        errors.append(
            f"Found {record_errors} incorrect cumulative team records."
        )

    # 7. Report incomplete games. These are not necessarily errors:
    # future or postponed games may not have final scores yet.
    incomplete = schedule[schedule["completed"] != 1]
    incomplete_games = incomplete.groupby(
        ["game_id", "date"],
        dropna=False,
    ).ngroups

    missing_opponents = int(
        schedule["opponent"].isna().sum()
        + (schedule["opponent"].astype(str).str.strip() == "").sum()
    )
    missing_dates = int(
        schedule["date"].isna().sum()
        + (schedule["date"].astype(str).str.strip() == "").sum()
    )

    print(f"Uncompleted games: {incomplete_games:,}")
    print(f"Rows with missing opponents: {missing_opponents:,}")
    print(f"Rows with missing dates: {missing_dates:,}")

    if incomplete_games:
        warnings.append(
            f"{incomplete_games} games are not marked completed; "
            "they will not affect team records."
        )

    if missing_opponents or missing_dates:
        errors.append(
            "Some schedule rows have missing opponents or dates."
        )

    # Final result.
    print("\n" + "-" * 60)

    if errors:
        print(f"VALIDATION FAILED — {len(errors)} issue(s)")
        for issue in errors:
            print(f"  ERROR: {issue}")
    else:
        print("VALIDATION PASSED")

    for warning in warnings:
        print(f"  NOTE: {warning}")

    print("=" * 60)

    return len(errors) == 0


# ---------------------------------------------------------
# SAVE DATABASE
# ---------------------------------------------------------

def save_database(
    games: pd.DataFrame,
    schedule: pd.DataFrame,
    db_path: Path,
):
    """Create the database tables and replace the selected season."""

    if games.empty:
        raise RuntimeError(
            "No games were normalized. Database was not updated."
        )

    db_path.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(db_path, timeout=30) as conn:
                # Add tournament columns to existing databases if needed.
        for table in ("games", "team_schedules"):
            existing_columns = {
                row[1]
                for row in conn.execute(f"PRAGMA table_info({table})")
            }

            for column in ("tournament", "gametype", "notes"):
                if column not in existing_columns:
                    conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {column} TEXT"
                    )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS games (
                game_id TEXT,
                season INTEGER NOT NULL,
                date TEXT NOT NULL,
                home_team TEXT NOT NULL,
                away_team TEXT NOT NULL,
                home_score INTEGER,
                away_score INTEGER,
                home_result TEXT,
                away_result TEXT,
                completed INTEGER NOT NULL,
                tournament TEXT,
                gametype TEXT,
                notes TEXT,
                UNIQUE(season, game_id, date, home_team, away_team)
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS team_schedules (
                game_id TEXT,
                season INTEGER NOT NULL,
                date TEXT NOT NULL,
                team TEXT NOT NULL,
                opponent TEXT NOT NULL,
                result TEXT,
                team_score INTEGER,
                opponent_score INTEGER,
                team_record TEXT,
                location TEXT,
                completed INTEGER NOT NULL,
                tournament TEXT,
                gametype TEXT,
                notes TEXT
            )
        """)

        # Refresh only the season we're processing.
        conn.execute(
            "DELETE FROM games WHERE season = ?",
            (SEASON,),
        )

        conn.execute(
            "DELETE FROM team_schedules WHERE season = ?",
            (SEASON,),
        )

        games_to_save = games.copy()

        games_to_save.to_sql(
            "games",
            conn,
            if_exists="append",
            index=False,
        )

        schedule.to_sql(
            "team_schedules",
            conn,
            if_exists="append",
            index=False,
        )

    print(f"\nDatabase saved to: {db_path}")
    print(f"Unique games saved: {len(games)}")
    print(f"Team schedule rows saved: {len(schedule)}")
    print(f"Teams represented: {schedule['team'].nunique()}")


# ---------------------------------------------------------
# MAIN
# ---------------------------------------------------------

def main():
    print("=" * 60)
    print(f"Agrest Analytics Schedule Update — Season {SEASON}")
    print(f"Database: {DB_PATH}")
    print("=" * 60)

    raw_games = fetch_games(SEASON)
    # TEMPORARY DEBUG: inspect selected games from the original API response.
    for _, row in raw_games.iterrows():
        home = str(get_value(row, "homeTeam", "home_team"))
        away = str(get_value(row, "awayTeam", "away_team"))

        teams = {home.lower(), away.lower()}

        if teams == {"illinois", "missouri"}:
            print("\nILLINOIS-MISSOURI RAW API RECORD:")
            print(row.to_dict())

        if teams == {"illinois", "wisconsin"}:
            print("\nILLINOIS-WISCONSIN RAW API RECORD:")
            print(row.to_dict())

        if raw_games.empty:
            print("No games returned. Nothing to save.")
            return

    games = normalize_games(raw_games)

    if games.empty:
        raise RuntimeError(
            "The API returned data, but no games could be normalized. "
            "Inspect the API's actual field names before continuing."
        )

    schedule = build_team_schedules(games)

    if not validate_schedule_data(games, schedule):
        raise RuntimeError(
            "Schedule validation failed. Database was not updated. "
            "Review the validation errors above."
        )

    save_database(games, schedule, DB_PATH)

    print("\nSchedule update completed.")


if __name__ == "__main__":
    main()