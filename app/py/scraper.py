
import os
import json
import time
from pathlib import Path

import pandas as pd
import requests

import os
from pathlib import Path
from dotenv import load_dotenv

# scraper.py is in agrest_analytics/app/
# .env is in agrest_analytics/
PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

API_KEY = os.getenv("CBB_API_KEY")

if not API_KEY:
    raise RuntimeError(
        "CBB_API_KEY was not found in the project .env file."
    )

# -----------------------------
# CONFIGURATION
# -----------------------------
API_KEY = os.getenv("CBB_API_KEY")

SEASON = 2026  # 2025-26 season
START_DATE = "2025-11-01"
END_DATE = "2025-11-15"

BASE_URL = "https://api.collegebasketballdata.com"
OUTPUT_DIR = Path("data/cbb_play_by_play")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

if not API_KEY:
    raise RuntimeError(
        "Set your CBB_API_KEY environment variable first."
    )

session = requests.Session()
session.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Accept": "application/json",
})


def get_json(url, params=None, retries=4):
    """GET JSON with basic retry handling."""
    for attempt in range(retries):
        try:
            response = session.get(
                url, params=params, timeout=45
            )

            if response.status_code == 429:
                time.sleep(3 * (attempt + 1))
                continue

            response.raise_for_status()
            return response.json()

        except requests.RequestException:
            if attempt == retries - 1:
                raise
            time.sleep(2 * (attempt + 1))

    raise RuntimeError(f"Request failed: {url}")


def get_games():
    """Get the season's games and keep the requested dates."""
    data = get_json(
        f"{BASE_URL}/games",
        params={"season": SEASON}
    )

    games = pd.DataFrame(data)

    print("Response type:", type(data))

    if isinstance(data, list) and len(data) > 0:
        print("First game record:")
        print(data[0])
    elif isinstance(data, dict):
        print("Response keys:", data.keys())
        print("Response preview:", str(data)[:2000])

    print("DataFrame columns:", games.columns.tolist())

    if games.empty:
        raise RuntimeError(
            "No games returned. Check API access and season."
        )

    # Find the date column in the returned game records.
    date_col = next(
        (
            c for c in ["startDate", "gameStartDate", "date"]
            if c in games.columns
        ),
        None
    )

    if date_col is None:
        raise RuntimeError(
            f"Could not find a game date column. "
            f"Available columns: {games.columns.tolist()}"
        )

    games["_date"] = pd.to_datetime(
        games[date_col], errors="coerce", utc=True
    )

    start = pd.Timestamp(START_DATE, tz="UTC")
    end = pd.Timestamp(END_DATE, tz="UTC") + pd.Timedelta(days=1)

    games = games[
        games["_date"].ge(start) & games["_date"].lt(end)
    ].copy()

    if "id" not in games.columns:
        raise RuntimeError(
            "No id column returned by the games endpoint."
        )

    games = games.drop_duplicates("id")

    print(f"Games in date range: {len(games)}")
    return games


def flatten_play(play):
    """Preserve the event and extract player-level fields."""
    participants = play.get("participants") or []
    on_floor = play.get("onFloor") or []
    shot = play.get("shotInfo") or {}

    shooter = shot.get("shooter") or {}
    assister = shot.get("assistedBy") or {}
    location = shot.get("location") or {}

    row = {
        key: play.get(key)
        for key in [
            "id", "sourceId", "id", "gameStartDate",
            "season", "seasonType", "gameType",
            "period", "clock", "secondsRemaining",
            "team", "teamId", "opponent", "opponentId",
            "isHomeTeam", "homeScore", "awayScore",
            "playType", "playText", "scoringPlay",
            "shootingPlay", "scoreValue",
            "homeWinProbability", "wallclock"
        ]
    }

    row.update({
        "participant_names": json.dumps([
            p.get("name") for p in participants
        ]),
        "participant_ids": json.dumps([
            p.get("id") for p in participants
        ]),
        "on_floor": json.dumps(on_floor),
        "on_floor_names": json.dumps([
            p.get("name") for p in on_floor
        ]),
        "on_floor_ids": json.dumps([
            p.get("id") for p in on_floor
        ]),
        "shooter_name": shooter.get("name"),
        "shooter_id": shooter.get("id"),
        "shot_made": shot.get("made"),
        "shot_range": shot.get("range"),
        "assisted": shot.get("assisted"),
        "assisted_by": assister.get("name"),
        "assisted_by_id": assister.get("id"),
        "shot_x": location.get("x"),
        "shot_y": location.get("y"),
    })

    return row


def scrape():
    games = get_games()

    all_plays = []
    raw_games = []
    failed_games = []

    for i, game in enumerate(
        games.to_dict("records"), start=1
    ):
        game_id = game["id"]

        try:
            plays = get_json(
                f"{BASE_URL}/plays/game/{game_id}"
            )

            if not isinstance(plays, list):
                raise ValueError("Expected a list of plays")

            for play in plays:
                all_plays.append(flatten_play(play))

            raw_games.append({
                "id": game_id,
                "plays": plays
            })

            if i % 25 == 0 or i == len(games):
                print(
                    f"Processed {i}/{len(games)} games; "
                    f"{len(all_plays):,} plays collected"
                )

            # Be considerate of the API's request limits.
            time.sleep(0.15)

        except Exception as exc:
            print(f"Failed game {game_id}: {exc}")
            failed_games.append({
                "id": game_id,
                "error": str(exc)
            })

    # Save a flat table for analysis.
    plays_df = pd.DataFrame(all_plays)
    plays_df.to_csv(
        OUTPUT_DIR / "plays.csv", index=False
    )

    # Keep the complete nested API response too.
    with open(
        OUTPUT_DIR / "raw_plays.json",
        "w", encoding="utf-8"
    ) as f:
        json.dump(raw_games, f, ensure_ascii=False)

    pd.DataFrame(failed_games).to_csv(
        OUTPUT_DIR / "failed_games.csv", index=False
    )

    print("\nScrape complete.")
    print(f"Successful games: {len(raw_games)}")
    print(f"Failed games: {len(failed_games)}")
    print(f"Total plays: {len(plays_df):,}")
    print(f"Output directory: {OUTPUT_DIR.resolve()}")


if __name__ == "__main__":
    scrape()
