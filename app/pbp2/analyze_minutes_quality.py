
import json
from pathlib import Path
from collections import defaultdict

import pandas as pd


DATA_DIR = Path("app/pbp2")

PLAYS_FILE = DATA_DIR / "plays_d1_only.csv"
INTERVALS_FILE = DATA_DIR / "player_minutes_intervals_v2.csv"
OUTPUT_FILE = DATA_DIR / "team_minutes_estimation_impact.csv"


def analyze_team_estimation_impact():
    # --------------------------------------------------------
    # 1. Analyze reconstructed player-minutes
    # --------------------------------------------------------
    intervals = pd.read_csv(INTERVALS_FILE, low_memory=False)

    required = {
        "game_id", "team", "seconds", "confidence", "interval_status"
    }
    missing = required - set(intervals.columns)
    if missing:
        raise ValueError(
            f"Intervals file is missing columns: {sorted(missing)}"
        )

    intervals["seconds"] = pd.to_numeric(
        intervals["seconds"], errors="coerce"
    ).fillna(0)

    confidence = intervals["confidence"].fillna("").str.upper()
    status = intervals["interval_status"].fillna("").str.upper()

    intervals["confirmed_seconds"] = intervals["seconds"].where(
        status.eq("ASSIGNED") & confidence.isin(["HIGH", "MEDIUM"]),
        0
    )

    intervals["estimated_seconds"] = intervals["seconds"].where(
        status.eq("IMPUTED") | confidence.eq("LOW"),
        0
    )

    intervals["unclassified_seconds"] = intervals["seconds"].where(
        (intervals["confirmed_seconds"] == 0)
        & (intervals["estimated_seconds"] == 0),
        0
    )

    team_minutes = (
        intervals.groupby("team", dropna=False)
        .agg(
            confirmed_player_minutes=("confirmed_seconds", "sum"),
            estimated_player_minutes=("estimated_seconds", "sum"),
            unclassified_player_minutes=("unclassified_seconds", "sum"),
            total_player_minutes=("seconds", "sum"),
            games=("game_id", "nunique"),
        )
        .reset_index()
    )

    for column in [
        "confirmed_player_minutes",
        "estimated_player_minutes",
        "unclassified_player_minutes",
        "total_player_minutes",
    ]:
        team_minutes[column] /= 60

    team_minutes["estimated_pct"] = (
        100 * team_minutes["estimated_player_minutes"]
        / team_minutes["total_player_minutes"].replace(0, float("nan"))
    )

    team_minutes["unclassified_pct"] = (
        100 * team_minutes["unclassified_player_minutes"]
        / team_minutes["total_player_minutes"].replace(0, float("nan"))
    )

    # --------------------------------------------------------
    # 2. Count incomplete snapshots in the play-by-play
    # --------------------------------------------------------
    plays = pd.read_csv(PLAYS_FILE, low_memory=False)

    plays["game_id"] = plays["sourceId"].astype(str).str[:9]

    team_snapshot_counts = defaultdict(
        lambda: {
            "play_rows_with_team_snapshot": 0,
            "complete_snapshot_rows": 0,
            "incomplete_snapshot_rows": 0,
        }
    )

    unattributed_incomplete_rows = 0

    for _, row in plays[["on_floor", "game_id"]].iterrows():
        value = row["on_floor"]

        try:
            snapshot = (
                json.loads(value)
                if isinstance(value, str) and value.strip()
                else value
            )
        except (json.JSONDecodeError, TypeError):
            snapshot = None

        if not isinstance(snapshot, list):
            unattributed_incomplete_rows += 1
            continue

        # A valid snapshot must contain 10 player records and exactly
        # five players from each of two teams.
        valid_records = [
            p for p in snapshot
            if isinstance(p, dict)
            and p.get("name")
            and p.get("team")
        ]

        team_counts = {}
        for player in valid_records:
            team = str(player["team"]).strip()
            team_counts[team] = team_counts.get(team, 0) + 1

        complete = (
            len(snapshot) == 10
            and len(valid_records) == 10
            and len(team_counts) == 2
            and sorted(team_counts.values()) == [5, 5]
        )

        # Count each play row once for each team represented in it.
        for team in team_counts:
            team_snapshot_counts[team][
                "play_rows_with_team_snapshot"
            ] += 1

            if complete:
                team_snapshot_counts[team][
                    "complete_snapshot_rows"
                ] += 1
            else:
                team_snapshot_counts[team][
                    "incomplete_snapshot_rows"
                ] += 1

        if not team_counts:
            unattributed_incomplete_rows += 1

    snapshot_df = pd.DataFrame([
        {"team": team, **counts}
        for team, counts in team_snapshot_counts.items()
    ])

    # --------------------------------------------------------
    # 3. Combine results and rank affected teams
    # --------------------------------------------------------
    report = team_minutes.merge(
        snapshot_df,
        on="team",
        how="outer"
    )

    numeric_columns = [
        "confirmed_player_minutes",
        "estimated_player_minutes",
        "unclassified_player_minutes",
        "total_player_minutes",
        "games",
        "play_rows_with_team_snapshot",
        "complete_snapshot_rows",
        "incomplete_snapshot_rows",
    ]

    for column in numeric_columns:
        if column in report:
            report[column] = report[column].fillna(0)

    report["incomplete_snapshot_pct"] = (
        100 * report["incomplete_snapshot_rows"]
        / report["play_rows_with_team_snapshot"].replace(0, float("nan"))
    )

    # A combined measure of estimated player-minutes and incomplete
    # snapshot frequency. Keep these separate in interpretation.
    report = report.sort_values(
        ["estimated_player_minutes", "estimated_pct"],
        ascending=False
    )

    report.insert(0, "estimated_minutes_rank", range(1, len(report) + 1))

    report.to_csv(OUTPUT_FILE, index=False)

    display_columns = [
        "team",
        "estimated_player_minutes",
        "confirmed_player_minutes",
        "estimated_pct",
        "incomplete_snapshot_rows",
        "incomplete_snapshot_pct",
        "games",
    ]

    print("\nTOP 25 TEAMS BY ESTIMATED PLAYER-MINUTES")
    print(
        report[display_columns]
        .head(25)
        .round(2)
        .to_string(index=False)
    )

    print("\nTOP 25 TEAMS BY INCOMPLETE SNAPSHOT RATE")
    print(
        report.sort_values(
            "incomplete_snapshot_pct", ascending=False
        )[display_columns]
        .head(25)
        .round(2)
        .to_string(index=False)
    )

    print("\nUnattributed play rows with missing/unusable snapshots:",
          unattributed_incomplete_rows)
    print(f"\nFull report saved to: {OUTPUT_FILE}")

    return report


if __name__ == "__main__":
    analyze_team_estimation_impact()
