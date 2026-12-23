"""Export season shooting, turnover and rebound splits for the Team Stats page."""

import argparse
from pathlib import Path
from tempfile import NamedTemporaryFile

import pandas as pd

from compile_season_stats import GAME_KEYS, load_d1_roster, ratio, read_table, select_d1_games, team_key


BOX_COLUMNS = [
    "fgm", "fga", "fg3m", "fg3a", "ft_made", "ft_attempts",
    "offensive_rebounds", "defensive_rebounds", "turnovers",
]


def export_splits(folder, roster_path, output):
    _, aliases = load_d1_roster(roster_path)
    keys = [*GAME_KEYS, "team"]
    games = read_table(folder, "team_game_stats.csv", keys + ["full_possessions"], keys)
    games = select_d1_games(games, aliases)[keys + ["full_possessions"]]
    boxes = read_table(folder, "team_box_scores.csv", keys + BOX_COLUMNS, keys)
    boxes["team"] = team_key(boxes["team"]).map(aliases)
    paired = games.merge(
        boxes[keys + BOX_COLUMNS], on=keys, how="left", validate="one_to_one", indicator=True
    )
    totals = ["full_possessions", *BOX_COLUMNS]
    paired[totals] = paired[totals].apply(pd.to_numeric, errors="coerce")
    missing = paired[totals].isna()
    missing["full_possessions"] |= paired["full_possessions"].le(0)
    affected = missing.any(axis=1)
    if affected.any():
        skipped = paired.loc[affected, GAME_KEYS].drop_duplicates()
        print(f"Skipping {len(skipped):,} D-I contests with incomplete inputs for team stat splits.")
        for index in paired.index[affected]:
            row = paired.loc[index]
            reason = ", ".join(missing.columns[missing.loc[index]])
            if row["_merge"] == "left_only":
                reason = "no matching team box-score row"
            print(f"  Contest {row['contest_id']} | {row['team']} | {reason}")
        game_index = pd.MultiIndex.from_frame(paired[GAME_KEYS])
        paired = paired.loc[~game_index.isin(pd.MultiIndex.from_frame(skipped))]
    if paired.empty:
        raise ValueError("No qualifying contests have complete inputs. The existing export was preserved.")
    print(f"Using {len(paired) // 2:,} complete D-I contests for team stat splits.")
    opponents = paired.rename(columns={col: f"opp_{col}" for col in ["team", *totals]})
    paired = paired.merge(opponents, on=GAME_KEYS).query("team != opp_team")
    season = paired.groupby(["league", "season", "team"])[totals + [f"opp_{col}" for col in totals]].sum()
    result = pd.DataFrame(index=season.index)
    for prefix, side, other in [("", "off", "opp_"), ("opp_", "def", "")]:
        stats = season[[f"{prefix}{col}" for col in totals]].set_axis(totals, axis=1)
        result[f"efg_{side}"] = 100 * ratio(stats.fgm + 0.5 * stats.fg3m, stats.fga)
        result[f"to_{side}"] = 100 * ratio(stats.turnovers, stats.full_possessions)
        result[f"orb_{side}"] = 100 * ratio(
            stats.offensive_rebounds, stats.offensive_rebounds + season[f"{other}defensive_rebounds"]
        )
        result[f"ftr_{side}"] = ratio(stats.ft_attempts, stats.fga)
        result[f"fg2_{side}"] = 100 * ratio(stats.fgm - stats.fg3m, stats.fga - stats.fg3a)
        result[f"fg3_{side}"] = 100 * ratio(stats.fg3m, stats.fg3a)
        result[f"three_rate_{side}"] = 100 * ratio(stats.fg3a, stats.fga)
        result[f"ft_{side}"] = 100 * ratio(stats.ft_made, stats.ft_attempts)

    with NamedTemporaryFile(dir=output.parent, delete=False) as temp:
        temporary = Path(temp.name)
    try:
        result.to_csv(temporary, encoding="utf-8-sig", float_format="%.6f")
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"{len(result):,} teams written to {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Season batch output directory")
    parser.add_argument("--d1-teams", type=Path, required=True, help="Division I roster CSV")
    parser.add_argument("--output", type=Path, required=True, help="Path to team_stat_splits.csv beside team_stats.html")
    args = parser.parse_args()
    try:
        export_splits(args.folder, args.d1_teams, args.output)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
