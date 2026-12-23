"""Build the Player Stats leaderboard from the existing season exports."""

import argparse
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import pandas as pd

from compile_season_stats import GAME_KEYS, load_d1_roster, ratio, read_table, select_d1_games, team_key


def export_players(folder, roster_path, output):
    roster, aliases = load_d1_roster(roster_path)
    keys = [*GAME_KEYS, "team"]
    games = read_table(folder, "team_game_stats.csv", keys + ["full_possessions"], keys)
    games = select_d1_games(games, aliases)[keys + ["full_possessions"]]
    count_fields = [
        "points", "fgm", "fga", "fg3m", "fg3a", "ft_made", "ft_attempts",
        "turnovers", "offensive_rebounds", "defensive_rebounds", "blocks", "steals",
    ]
    player_keys = [*keys, "player"]
    players = read_table(
        folder, "player_box_scores.csv", player_keys + count_fields + ["seconds_played"], player_keys
    )
    players = players.loc[players["player"].str.strip().str.casefold().ne("team")].copy()
    players["team"] = team_key(players["team"]).map(aliases)
    players = players.merge(games[keys], on=keys, validate="many_to_one")
    team_seconds = players.groupby(keys)["seconds_played"].sum(min_count=1) / 5
    box_fields = ["fga", "fg3a", "ft_attempts", "turnovers", "offensive_rebounds", "defensive_rebounds"]
    boxes = read_table(folder, "team_box_scores.csv", keys + box_fields, keys)
    boxes["team"] = team_key(boxes["team"]).map(aliases)
    boxes = games.merge(boxes[keys + box_fields], on=keys, how="left", validate="one_to_one")
    boxes = boxes.join(team_seconds.rename("game_seconds"), on=keys)
    opponents = boxes.rename(columns={column: f"opp_{column}" for column in boxes if column not in GAME_KEYS})
    boxes = boxes.merge(opponents, on=GAME_KEYS).query("team != opp_team")
    rows = players.merge(boxes, on=keys, suffixes=("", "_team"), validate="many_to_one")
    # Game totals are prorated by the player's share of game time.
    share = ratio(rows.seconds_played, rows.game_seconds).where(rows.seconds_played.gt(0) & rows.seconds_played.le(rows.game_seconds))
    used = rows.fga + .44 * rows.ft_attempts + rows.turnovers
    opportunities = {
        "usage": (used, rows.fga_team + .44 * rows.ft_attempts_team + rows.turnovers_team),
        "orb_pct": (rows.offensive_rebounds, rows.offensive_rebounds_team + rows.opp_defensive_rebounds),
        "drb_pct": (rows.defensive_rebounds, rows.defensive_rebounds_team + rows.opp_offensive_rebounds),
        "blk_pct": (rows.blocks, rows.opp_fga - rows.opp_fg3a),
        "stl_pct": (rows.steals, rows.opp_full_possessions),
    }
    group_keys = ["league", "season", "team", "player"]
    group = rows.groupby(group_keys)
    totals = group[count_fields].sum(min_count=1)
    result = totals[["fg3m", "fg3a"]].copy()
    result["fg2m"] = totals.fgm - totals.fg3m
    result["fg2a"] = totals.fga - totals.fg3a
    result["ppg"] = ratio(totals.points, group.size())
    for metric, numerator, denominator in [
        ("fg2_pct", result.fg2m, result.fg2a),
        ("fg3_pct", totals.fg3m, totals.fg3a),
        ("ft_pct", totals.ft_made, totals.ft_attempts),
        ("efg_pct", totals.fgm + .5 * totals.fg3m, totals.fga),
        ("ts_pct", totals.points, 2 * (totals.fga + .44 * totals.ft_attempts)),
        ("to_pct", totals.turnovers, totals.fga + .44 * totals.ft_attempts + totals.turnovers),
    ]:
        result[metric] = 100 * ratio(numerator, denominator)
    for metric, (numerator, denominator) in opportunities.items():
        exposure = share * denominator
        eligible = numerator.notna() & exposure.gt(0)
        sample = rows[group_keys].assign(numerator=numerator.where(eligible), exposure=exposure.where(eligible))
        sums = sample.groupby(group_keys)[["numerator", "exposure"]].sum(min_count=1)
        result[metric] = 100 * ratio(sums.numerator, sums.exposure)

    result = result.reset_index().merge(roster, on="team", how="left", validate="many_to_one")
    result["clip"] = float("nan")
    clip_path = folder / "rankings_sos" / "crest_player_ratings.csv"
    if clip_path.is_file():
        ratings = pd.read_csv(clip_path)
        identities = ratings.player_id.map(json.loads)
        clip = ratings.assign(
            team=team_key(identities.str[0]).map(aliases),
            player=team_key(identities.str[1]),
        ).dropna(subset=["team", "player"])
        clip["crest"] = pd.to_numeric(clip["crest"], errors="coerce")
        clip = clip.loc[clip["crest"].notna() & ~clip["crest"].isin([float("inf"), float("-inf")])]
        ratings_by_player = clip.groupby(["team", "player"])["crest"]
        conflicting = ratings_by_player.nunique().gt(1)
        if conflicting.any():
            print(f"Leaving CLIP blank for {conflicting.sum():,} identities with conflicting ratings.")
            for team, player in conflicting[conflicting].index:
                print(f"  {team} | {player}")
        lookup = ratings_by_player.first().mask(conflicting)
        keys = pd.MultiIndex.from_arrays([result.team, team_key(result.player)])
        result["clip"] = lookup.reindex(keys).to_numpy()

    with NamedTemporaryFile(dir=output.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        result.to_csv(temporary, index=False, encoding="utf-8-sig", float_format="%.6f")
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"{len(result):,} player rows written to {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--d1-teams", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("player_stats.csv"))
    args = parser.parse_args()
    try:
        export_players(args.folder, args.d1_teams, args.output)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
