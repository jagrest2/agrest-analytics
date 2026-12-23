"""
Agrest Analytics: refresh college basketball efficiency ratings.

Place this file in your Agrest Analytics project root (the folder containing
main.py and the app/ directory). Set CBB_DATA_API_KEY in your environment
before running it.

This refreshes season 2027 (the 2026-27 season) and writes to app/ratings.db.
"""
import os
import time
import sqlite3
from pathlib import Path
from requests.exceptions import ConnectionError, Timeout
import numpy as np
import pandas as pd
import requests

PROJECT_DIR = Path(__file__).resolve().parent
DB_PATH = PROJECT_DIR / "app" / "ratings.db"
SEASON = 2027

# Manual conference overrides for the 2026-27 season.
CONFERENCE_OVERRIDES = {
    "Gonzaga": "Pac-12",
    "Washington State": "Pac-12",
    "Oregon State": "Pac-12",
    "Boise State": "Pac-12",
    "Colorado State": "Pac-12",
    "Fresno State": "Pac-12",
    "Utah State": "Pac-12",
    "Texas State": "Pac-12",
    "San Diego State": "Pac-12",
    "Eastern Kentucky" : "UAC",
    "Austin Peay" : "UAC",
    "Central Arkansas" : "UAC",
    "West Georgia" : "UAC",
    "North Alabama" : "UAC",
    "Southern Utah": "Big Sky",
    "Utah Tech": "Big Sky",
    "Utah Valley": "Big West",
    "Sacramento St" : "Big West",
    "California Baptist": "Big West",
    "UC Davis" : "MWC",
    "Hawai'i" : "MWC",
    "Louisiana Tech": "Sun Belt",
    "UTEP": "MWC",
    "Northern Illinois": "Horizon",
    "Tennessee Tech": "SoCon",
    "Little Rock": "UAC",
    "Denver": "WCC",
}

# Rename conferences in the final ratings.
CONFERENCE_NAME_OVERRIDES = {
    "Mountain West": "MWC",
}

# Rename schools in the final ratings.
SCHOOL_NAME_OVERRIDES = {
    "Florida Gulf Coast": "FGCU",
    "Queens University": "Queens",
    "South Carolina Upstate": "USC Upstate",
    "Cal State Bakersfield": "CS Bakersfield",
    "Cal State Northridge": "CS Northridge",
    "Cal State Fullerton": "CS Fullerton",
    "Florida International": "FIU",
    "Florida Atlantic": "FAU",
    "Maryland Eastern Shore": "UMES",
    "North Carolina A&T": "NC A&T",
    "North Carolina Central": "NC Central",
    "North Carolina State": "NC State",
    "Long Island University": "LIU",
    "Central Connecticut State": "CCSU",
    "Fairleigh Dickinson": "FDU",
    "Southeast Missouri State": "SEMO",
    "East Tennessee State": "ETSU",
    "Texas A&M-Corpus Christi": "TAMU-CC",
    "UT Rio Grande Valley": "UTRGV",
    "St. Thomas-Minnesota": "St. Thomas",
    "Mississippi Valley State": "MVSU",
}

API_URL = "https://api.collegebasketballdata.com/games/teams"


def season_date_ranges(season: int):
    """Season 2027 means Nov 2026 through Apr 2027."""
    previous = season - 1
    return [
        (f"{previous}-11-01", f"{season}-04-30"),
    ]



def fetch_games(season: int) -> pd.DataFrame:
    api_key = os.getenv("CBB_API_KEY")

    if not api_key:
        raise RuntimeError("CBB_API_KEY is not set.")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }

    all_games = []
    request_count = 0

    for start_date, end_date in season_date_ranges(season):
        description = f"{start_date} through {end_date}"
        print(f"\nFetching {description}...")

        response = None

        for attempt in range(1, 5):
            request_count += 1

            try:
                response = requests.get(
                    API_URL,
                    headers=headers,
                    params={
                        "season": season,
                        "startDateRange": start_date,
                        "endDateRange": end_date,
                    },
                    timeout=60,
                )

                # A monthly quota error cannot be fixed by retrying.
                if response.status_code == 429:
                    if "monthly call quota exceeded" in response.text.lower():
                        raise RuntimeError(
                            "Monthly API quota exceeded. "
                            "Stopping without saving ratings."
                        )

                    if attempt < 4:
                        retry_after = response.headers.get("Retry-After")

                        try:
                            wait_seconds = float(retry_after)
                        except (TypeError, ValueError):
                            wait_seconds = 5 * (2 ** (attempt - 1))

                        print(
                            f"  Rate limited. Waiting "
                            f"{wait_seconds:g} seconds before retry "
                            f"{attempt + 1}/4..."
                        )

                        time.sleep(wait_seconds)
                        continue

                response.raise_for_status()
                break

            except (ConnectionError, Timeout) as exc:
                print(f"  Connection attempt {attempt}/4 failed: {exc}")

                if attempt < 4:
                    time.sleep(5 * attempt)
                else:
                    raise RuntimeError(
                        f"Could not fetch {description}."
                    ) from exc

        if response is None:
            raise RuntimeError(f"No response received for {description}.")

        response.raise_for_status()

        chunk = response.json()

        if not isinstance(chunk, list):
            raise RuntimeError(
                f"Unexpected API response for {description}."
            )

        print(f"  Retrieved {len(chunk):,} rows.")
        all_games.extend(chunk)

        # Leave a little more room between API calls.
        time.sleep(2)

    print(f"Total API requests used: {request_count}")
    print(f"Date ranges completed: {len(season_date_ranges(season))}")
    print(f"Total rows retrieved: {len(all_games):,}")

    df = pd.DataFrame(all_games)

    if df.empty:
        print("No games available yet. Skipping ratings update.")
        return pd.DataFrame()

    before = len(df)
    df = df.loc[~df.astype(str).duplicated()].copy()

    print(
        f"Rows fetched: {before}; "
        f"exact duplicate rows removed: {before - len(df)}"
    )

    required = {
        "teamId", "team", "conference", "opponentId", "opponent",
        "opponentConference", "pace", "teamStats", "opponentStats"
    }

    missing = required - set(df.columns)

    if missing:
        raise RuntimeError(
            "API response is missing expected fields: "
            + ", ".join(sorted(missing))
        )

    df = df[
        [
            "teamId", "team", "conference", "opponentId", "opponent",
            "opponentConference", "neutralSite", "isHome", "pace",
            "teamStats", "opponentStats"
        ]
    ].copy()

    def parse_dict(value):
        if isinstance(value, dict):
            return value

        if isinstance(value, str):
            import ast
            import json

            try:
                return json.loads(value)
            except (ValueError, TypeError):
                try:
                    result = ast.literal_eval(value)
                    return result if isinstance(result, dict) else {}
                except (ValueError, SyntaxError, TypeError):
                    return {}

        return {}

    team_stats = pd.json_normalize(
        df["teamStats"].apply(parse_dict)
    ).add_prefix("team_")

    opp_stats = pd.json_normalize(
        df["opponentStats"].apply(parse_dict)
    ).add_prefix("opp_")

    df = df.drop(columns=["teamStats", "opponentStats"])

    df = pd.concat(
        [
            df.reset_index(drop=True),
            team_stats.reset_index(drop=True),
            opp_stats.reset_index(drop=True),
        ],
        axis=1,
    )

    needed = [
        "team", "conference", "opponent", "opponentConference",
        "teamId", "opponentId",

        # Team box score
        "team_points.total",
        "team_fieldGoals.attempted",
        "team_rebounds.offensive",
        "team_turnovers.total",
        "team_freeThrows.attempted",

        # Opponent box score
        "opp_points.total",
        "opp_fieldGoals.attempted",
        "opp_rebounds.offensive",
        "opp_turnovers.total",
        "opp_freeThrows.attempted",
    ]

    missing = set(needed) - set(df.columns)

    if missing:
        raise RuntimeError(
            "Expanded API stats are missing expected fields: "
            + ", ".join(sorted(missing))
        )

    return df[needed].copy()

def apply_name_overrides(df: pd.DataFrame) -> pd.DataFrame:
    """Apply manual school and conference name changes."""

    df = df.copy()

    # Rename schools.
    for col in ["team", "opponent"]:
        if col in df.columns:
            df[col] = df[col].replace(SCHOOL_NAME_OVERRIDES)

    # Rename conferences.
    for col in ["conference", "opponentConference"]:
        if col in df.columns:
            df[col] = df[col].replace(CONFERENCE_NAME_OVERRIDES)

    return df


def calculate_iterative_sos(
    games_df: pd.DataFrame, max_iterations: int = 100, tolerance: float = 0.0001
) -> pd.DataFrame:
    games_df = games_df.copy()
    games_df["Conference_clean"] = games_df["conference"].replace(
        r"^\s*$", np.nan, regex=True
    )
    games_df["OpponentConference_clean"] = games_df["opponentConference"].replace(
        r"^\s*$", np.nan, regex=True
    )
    games_df = games_df.dropna(
        subset=["Conference_clean", "OpponentConference_clean"]
    ).copy()


    numeric_columns = [
        "team_points.total",
        "opp_points.total",
        "team_fieldGoals.attempted",
        "team_rebounds.offensive",
        "team_turnovers.total",
        "team_freeThrows.attempted",
        "opp_fieldGoals.attempted",
        "opp_rebounds.offensive",
        "opp_turnovers.total",
        "opp_freeThrows.attempted",
    ]

    for col in numeric_columns:
        games_df[col] = pd.to_numeric(games_df[col], errors="coerce")

    games_df = games_df.dropna(
        subset=numeric_columns
    ).copy()

    # Calculate estimated possessions independently for each team.
    games_df["team_poss"] = (
        games_df["team_fieldGoals.attempted"]
        - games_df["team_rebounds.offensive"]
        + games_df["team_turnovers.total"]
        + 0.44 * games_df["team_freeThrows.attempted"]
    )

    games_df["opp_poss"] = (
        games_df["opp_fieldGoals.attempted"]
        - games_df["opp_rebounds.offensive"]
        + games_df["opp_turnovers.total"]
        + 0.44 * games_df["opp_freeThrows.attempted"]
    )

    # Use the average of both teams' estimates as game possessions.
    games_df["game_poss"] = (
        games_df["team_poss"] + games_df["opp_poss"]
    ) / 2

    games_df = games_df[
        (games_df["game_poss"] > 0)
        & (games_df["team_poss"] > 0)
        & (games_df["opp_poss"] > 0)
    ].copy()

    if games_df.empty:
        raise RuntimeError("No usable games remain after possession calculations.")

    teams = games_df["team"].dropna().unique()

    # Keep only games where both teams are in the Division I team list.
    games_df = games_df[
        games_df["opponent"].isin(teams)
    ].copy()

    print(f"Division I team-game rows retained: {len(games_df)}")
    print(
        f"Estimated unique games: "
        f"{games_df.assign(
    game_pair=games_df.apply(
        lambda row: tuple(sorted([row["teamId"], row["opponentId"]])),
        axis=1
        )
    )["game_pair"].nunique()}"
    )

    total_points = float(
        (games_df["team_points.total"] + games_df["opp_points.total"]).sum()
    )

    total_possessions = float(
        games_df["game_poss"].sum() * 2
    )


    if total_possessions <= 0:
        raise RuntimeError("Total possessions must be positive.")

    league_avg_eff = (total_points / total_possessions) * 100
    league_avg_pace = float(games_df["game_poss"].mean())

    team_stats = {}

    for team in teams:
        team_games = games_df[games_df["team"] == team]

        pts_scored = float(team_games["team_points.total"].sum())
        pts_allowed = float(team_games["opp_points.total"].sum())
        poss_total = float(team_games["game_poss"].sum())
        game_count = len(team_games)

        # Calculate wins and losses.
        wins = int(
            (team_games["team_points.total"] > team_games["opp_points.total"]).sum()
        )

        losses = int(
            (team_games["team_points.total"] < team_games["opp_points.total"]).sum()
        )

        record = f"{wins}-{losses}"

        if poss_total <= 0 or game_count == 0:
            continue

        opponents = [
            opp for opp in team_games["opponent"].tolist()
            if opp in teams
        ]

        team_stats[team] = {
            "team": team,
            "conference": team_games["Conference_clean"].iloc[0],
            "games_played": game_count,
            "record": record,
            "raw_oe": (pts_scored / poss_total) * 100,
            "raw_de": (pts_allowed / poss_total) * 100,
            "raw_pace": poss_total / game_count,
            "opponents": opponents,
        }


    ratings = pd.DataFrame.from_dict(team_stats, orient="index")
    if ratings.empty:
        raise RuntimeError("No teams available for rating calculations.")


    ratings["adj_oe"] = ratings["raw_oe"]
    ratings["adj_de"] = ratings["raw_de"]
    ratings["adj_pace"] = ratings["raw_pace"]

    for iteration in range(1, max_iterations + 1):
        previous_adj_oe = ratings["adj_oe"].copy()
        new_adj_oe, new_adj_de, new_adj_pace = {}, {}, {}

        for team in ratings.index:
            opponents = [opp for opp in ratings.loc[team, "opponents"] if opp in ratings.index]
            if not opponents:
                new_adj_oe[team] = ratings.loc[team, "raw_oe"]
                new_adj_de[team] = ratings.loc[team, "raw_de"]
                new_adj_pace[team] = ratings.loc[team, "raw_pace"]
                continue

            opp_avg_de = ratings.loc[opponents, "adj_de"].mean()
            opp_avg_oe = ratings.loc[opponents, "adj_oe"].mean()
            opp_avg_pace = ratings.loc[opponents, "adj_pace"].mean()

            new_adj_oe[team] = (
                ratings.loc[team, "raw_oe"] * league_avg_eff / opp_avg_de
                if opp_avg_de else ratings.loc[team, "raw_oe"]
            )
            new_adj_de[team] = (
                ratings.loc[team, "raw_de"] * league_avg_eff / opp_avg_oe
                if opp_avg_oe else ratings.loc[team, "raw_de"]
            )
            new_adj_pace[team] = (
                ratings.loc[team, "raw_pace"] * league_avg_pace / opp_avg_pace
                if opp_avg_pace else ratings.loc[team, "raw_pace"]
            )

        ratings["adj_oe"] = pd.Series(new_adj_oe)
        ratings["adj_de"] = pd.Series(new_adj_de)
        ratings["adj_pace"] = pd.Series(new_adj_pace)

        max_change = float((ratings["adj_oe"] - previous_adj_oe).abs().max())
        if max_change < tolerance:
            print(f"Convergence reached after {iteration} iterations.")
            break

    ratings["net_eff"] = ratings["adj_oe"] - ratings["adj_de"]


    ratings["off_sos"] = ratings["opponents"].apply(
        lambda opps: ratings.loc[[o for o in opps if o in ratings.index], "adj_oe"].mean()
        if any(o in ratings.index for o in opps) else np.nan
    )
    ratings["def_sos"] = ratings["opponents"].apply(
        lambda opps: ratings.loc[[o for o in opps if o in ratings.index], "adj_de"].mean()
        if any(o in ratings.index for o in opps) else np.nan
    )
    ratings["sos_net"] = ratings["opponents"].apply(
        lambda opps: ratings.loc[[o for o in opps if o in ratings.index], "net_eff"].mean()
        if any(o in ratings.index for o in opps) else np.nan
    )

    output = ratings[
        [
            "team",
            "conference",
            "games_played",
            "record",
            "net_eff",
            "adj_oe",
            "adj_de",
            "adj_pace",
            "sos_net",
            "off_sos",
            "def_sos",
        ]
    ].copy()

    output = output.sort_values("net_eff", ascending=False).round(2)
    output["games_played"] = output["games_played"].astype(int)
    return output.reset_index(drop=True)




def save_to_sqlite(output_df: pd.DataFrame, season: int, db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)

    to_save = output_df.copy()
    to_save["season"] = int(season)
    to_save["games_played"] = to_save["games_played"].fillna(0).astype(int)

    if to_save.empty:
        raise RuntimeError("Refusing to save an empty ratings table.")

    with sqlite3.connect(str(db_path), timeout=30) as conn:

        # Keep a backup of the existing table.
        conn.execute("DROP TABLE IF EXISTS efficiency_ratings_old")

        existing = conn.execute("""
            SELECT name FROM sqlite_master
            WHERE type='table' AND name='efficiency_ratings'
        """).fetchone()

        if existing:
            conn.execute("""
                ALTER TABLE efficiency_ratings
                RENAME TO efficiency_ratings_old
            """)

        # Create the new table in the desired column order.
        conn.execute("""
            CREATE TABLE efficiency_ratings (
                team TEXT,
                conference TEXT,
                games_played INTEGER DEFAULT 0,
                record TEXT DEFAULT '0-0',
                net_eff REAL,
                adj_oe REAL,
                adj_de REAL,
                adj_pace REAL,
                sos_net REAL,
                off_sos REAL,
                def_sos REAL,
                season INTEGER
            )
        """)

        # Preserve all previous seasons.
        if existing:
            old_columns = {
                row[1] for row in conn.execute(
                    "PRAGMA table_info(efficiency_ratings_old)"
                ).fetchall()
            }

            def old_col(name, fallback):
                return name if name in old_columns else fallback

            conn.execute(f"""
                INSERT INTO efficiency_ratings (
                    team, conference, games_played, record,
                    net_eff, adj_oe, adj_de, adj_pace,
                    sos_net, off_sos, def_sos, season
                )
                SELECT
                    team,
                    conference,
                    {old_col('games_played', '0')},
                    {old_col('record', "'0-0'")},
                    net_eff,
                    adj_oe,
                    adj_de,
                    adj_pace,
                    sos_net,
                    off_sos,
                    def_sos,
                    season
                FROM efficiency_ratings_old
                WHERE CAST(season AS INTEGER) != ?
            """, (int(season),))

            conn.execute("DROP TABLE efficiency_ratings_old")

        # Insert the newly calculated season.
        to_save.to_sql(
            "efficiency_ratings",
            conn,
            if_exists="append",
            index=False
        )

    print(f"Saved {len(to_save)} teams for season {season} to {db_path}")






def add_unrated_teams(ratings: pd.DataFrame, db_path: Path) -> pd.DataFrame:
    """Carry forward the previous season's team list and zero-fill unrated teams."""

    with sqlite3.connect(str(db_path)) as conn:
        teams = pd.read_sql_query(
            """
            SELECT DISTINCT team, conference
            FROM efficiency_ratings
            WHERE CAST(season AS INTEGER) = 2026
            """,
            conn
        )

    # 2027 Division I membership changes.
    teams = teams[
        ~teams["team"].str.casefold().isin([
            "st. francis (pa)",
            "saint francis (pa)",
        ])
    ].copy()

    # Add West Florida to the 2027 Division I team list.
    teams = pd.concat(
        [
            teams,
            pd.DataFrame([{
                "team": "West Florida",
                "conference": "ASUN"
            }])
        ],
        ignore_index=True
    )

    if teams.empty or len(teams) < 100:
        raise RuntimeError(
            "Could not find a complete previous-season team list. "
            "No ratings were saved."
        )

    print(f"Loaded {len(teams)} teams from the 2026 ratings table.")

    # IMPORTANT: Rename previous-season teams BEFORE merging.
    teams["team"] = teams["team"].replace(SCHOOL_NAME_OVERRIDES)

    teams["conference"] = teams["conference"].replace(
        CONFERENCE_NAME_OVERRIDES
    )

    # Create placeholder values.
    zero_columns = [
        "net_eff", "adj_oe", "adj_de", "adj_pace",
        "sos_net", "off_sos", "def_sos",
        "games_played"
    ]

    teams["record"] = "0-0"

    for col in zero_columns:
        teams[col] = 0

    # Merge actual 2027 ratings into the complete team list.
    actual = ratings.drop(columns=["conference"], errors="ignore")

    combined = teams.merge(
        actual,
        on="team",
        how="left",
        suffixes=("", "_actual")
    )

    # Replace placeholders with actual calculated values.
    for col in zero_columns:
        actual_col = f"{col}_actual"

        if actual_col in combined.columns:
            combined[col] = combined[actual_col].combine_first(
                combined[col]
            )
            combined = combined.drop(columns=[actual_col])

    # Replace placeholder records with actual records.
    if "record_actual" in combined.columns:
        combined["record"] = combined["record_actual"].combine_first(
            combined["record"]
        )
        combined = combined.drop(columns=["record_actual"])

    # Ensure games played is an integer.
    combined["games_played"] = (
        combined["games_played"].fillna(0).astype(int)
    )

    # Apply manual conference overrides AFTER the merge.
    combined["conference"] = combined["team"].map(
        CONFERENCE_OVERRIDES
    ).fillna(combined["conference"])

    combined["conference"] = combined["conference"].replace(
        CONFERENCE_NAME_OVERRIDES
    )

    combined = combined.sort_values(
        "net_eff", ascending=False
    ).reset_index(drop=True)

    # Final verification.
    print("\nFINAL VERIFICATION:")
    print(combined[
        ["team", "conference", "games_played", "record"]
    ].head(20).to_string(index=False))

    rated_count = combined["adj_oe"].ne(0).sum()
    print(f"\nTeams with actual 2027 ratings: {rated_count}")
    print(f"Teams with placeholder ratings: {len(combined) - rated_count}")

    return combined


def main():
    print(f"Refreshing season {SEASON} using database {DB_PATH}")

    games = fetch_games(SEASON)
    games = apply_name_overrides(games)


    if games.empty:
        print("No ratings changed. The next scheduled run will try again.")
        return

    ratings = calculate_iterative_sos(games)

    print(f"Teams with calculated ratings: {len(ratings)}")

    # Add every team from the previous season.
    ratings = add_unrated_teams(ratings, DB_PATH)

    # Save the complete 2027 ratings table.
    save_to_sqlite(ratings, SEASON, DB_PATH)

    print("Refresh completed successfully.")


if __name__ == "__main__":
    main()
