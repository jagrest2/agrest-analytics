
import json
import os
from pathlib import Path

import pandas as pd
import requests

# Project paths
BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "app" / "data" / "player_season"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

API_URL = "https://api.collegebasketballdata.com/stats/player/season"


def scrape_player_season(season: int = 2027):
    # Support either environment-variable name used in this project.
    api_key = (
        os.getenv("CBB_API_KEY")
        or os.getenv("CBB_DATA_API_KEY")
    )

    if not api_key:
        raise RuntimeError(
                "API key missing. Set CBB_API_KEY or CBB_DATA_API_KEY "
                "in your environment before running this script."
            )

    response = requests.get(
        API_URL,
        params={"season": season},
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        },
        timeout=60,
    )
    if response.status_code == 429:
        print("API RATE LIMIT HIT")
        print("Retry-After:", response.headers.get("Retry-After"))
        print("Response:", response.text)
        raise RuntimeError("CollegeBasketballData API rate limit reached.")

    response.raise_for_status()

    players = response.json()

    if not isinstance(players, list):
        raise RuntimeError("Unexpected response: expected a list of players.")

    if not players:
        raise RuntimeError(
            f"No player records returned for season {season}. "
            "Existing files were not changed."
        )

    # Confirm the response has the fields needed to assign players to teams.
    required_fields = {"team", "name", "season"}
    missing = required_fields - set(players[0].keys())
    if missing:
        raise RuntimeError(
            f"API response is missing required fields: {sorted(missing)}"
        )

    # Keep only the requested season.
    # Keep only valid records for the requested season.
    players = [
        player for player in players
        if str(player.get("season", "")) == str(season)
    ]

    if not players:
        raise RuntimeError(
            f"No player records returned for season {season}. "
            "Existing files were not changed."
        )

    # Safely convert minutes for sorting.
    def get_minutes(player):
        try:
            return float(player.get("minutes") or 0)
        except (ValueError, TypeError):
            return 0

    # Sort by team, then playing time.
    players.sort(
        key=lambda player: (
            str(player.get("team", "")).casefold(),
            -get_minutes(player),
            str(player.get("name", "")).casefold(),
        )
    )

    json_path = OUTPUT_DIR / f"players_{season}.json"
    csv_path = OUTPUT_DIR / f"players_{season}.csv"

    # Write temporary files first so an interrupted run doesn't
    # leave partially written output files.
    temp_json = json_path.with_suffix(".json.tmp")
    temp_csv = csv_path.with_suffix(".csv.tmp")

    temp_json.write_text(
        json.dumps(players, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    # Flatten nested statistics for convenient inspection in Excel.
    flat_df = pd.json_normalize(players, sep="_")
    flat_df.to_csv(temp_csv, index=False)

    temp_json.replace(json_path)
    temp_csv.replace(csv_path)

    team_count = len({
        str(player.get("team", "")).strip()
        for player in players
        if player.get("team")
    })

    print(f"Season: {season}")
    print(f"Player records: {len(players):,}")
    print(f"Teams represented: {team_count:,}")
    print(f"JSON saved to: {json_path}")
    print(f"CSV saved to:  {csv_path}")


if __name__ == "__main__":
    scrape_player_season(2027)
