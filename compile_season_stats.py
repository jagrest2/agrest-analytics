"""Aggregate Agrest Analytics game exports into team and player season stats."""

import argparse
from pathlib import Path

import pandas as pd


GAME_KEYS = ["league", "season", "contest_id"]
PLAYER_TOTALS = [
    "points", "assists", "offensive_rebounds", "defensive_rebounds", "total_rebounds",
    "steals", "blocks", "turnovers", "fouls_committed", "fouls_drawn",
    "fgm", "fga", "fg2m", "fg2a", "fg3m", "fg3a", "ft_made", "ft_attempts",
    "seconds_played", "off_possessions", "def_possessions", "plus_minus",
]


def read_table(folder, filename, required, unique_keys):
    frame = pd.read_csv(folder / filename, dtype={"contest_id": str})
    missing = set(required) - set(frame)
    if missing:
        raise ValueError(
            f"{filename} is missing {', '.join(sorted(missing))}. "
            "Rerun --season-batch with the updated parse_ncaa_pbp.py."
        )
    if frame.empty or frame[unique_keys].isna().any().any() or frame.duplicated(unique_keys).any():
        raise ValueError(f"{filename} must contain nonempty, unique rows by {unique_keys}.")
    return frame


def ratio(numerator, denominator):
    return numerator / denominator.where(denominator.gt(0))


def team_key(names):
    return (names.str.normalize("NFKC").str.replace(r"\s+", " ", regex=True)
            .str.strip().str.casefold())


def load_d1_roster(path):
    roster = pd.read_csv(path, dtype=str, keep_default_na=False)
    if "team" not in roster:
        raise ValueError("The Division I roster needs a team column.")
    roster["team"] = roster["team"].str.strip()
    roster["team_key"] = team_key(roster["team"])
    if roster.empty or roster["team_key"].eq("").any() or roster["team_key"].duplicated().any():
        raise ValueError("The Division I roster must contain unique, nonblank team names.")
    aliases = roster[["team_key", "team"]]
    if "source_team" in roster:
        alternate = roster.assign(team_key=team_key(roster["source_team"]))
        aliases = pd.concat([aliases, alternate.loc[alternate["team_key"].ne(""), aliases.columns]])
    aliases = aliases.drop_duplicates()
    if aliases["team_key"].duplicated().any():
        raise ValueError("A roster alias maps to more than one Division I team.")
    roster_columns = ["team"] + (["conference"] if "conference" in roster.columns else [])
    return roster[roster_columns], aliases.set_index("team_key")["team"]


def select_d1_games(games, aliases):
    mapped = games.assign(team=team_key(games["team"]).map(aliases))
    counts = mapped.groupby(GAME_KEYS)["team"].agg(["count", "nunique"])
    eligible = counts.loc[counts["count"].eq(2) & counts["nunique"].eq(2)].reset_index()[GAME_KEYS]
    if eligible.empty:
        raise ValueError("No Division I matchups found. Check roster names against team_game_stats.csv.")
    print(f"Included {len(eligible):,} D1 vs D1 contests. Excluded {len(counts) - len(eligible):,} contests.")
    return mapped.merge(eligible, on=GAME_KEYS, validate="many_to_one")


def adjust_efficiencies(season, matchups, scope, max_iterations=1000, tolerance=1e-5):
    """Adjust raw efficiency by the average strength of each team's opponents."""
    raw = season[[f"{scope}_off_eff", f"{scope}_def_eff"]].copy()
    raw.columns = ["oe", "de"]
    weights = season[[f"{scope}_possessions", f"opponent_{scope}_possessions"]].copy()
    weights.columns = raw.columns
    league_eff = 100 * season[f"{scope}_points"].sum() / max(
        season[f"{scope}_possessions"].sum(), 1e-12
    )
    # Use one observation per contest. Rematches count again, in both directions.
    team_keys = matchups[["league", "season", "team"]]
    opponent_keys = pd.MultiIndex.from_frame(
        matchups[["league", "season", "opponent"]].rename(columns={"opponent": "team"})
    )

    def opponent_average(values):
        return team_keys.join(
            values.reindex(opponent_keys).set_axis(team_keys.index)
        ).groupby(["league", "season", "team"]).mean().reindex(raw.index)

    adjusted = raw.copy()
    if league_eff > 0:
        for iteration in range(1, max_iterations + 1):
            opponents = opponent_average(adjusted.where(adjusted.gt(0)))
            factors = opponents[["de", "oe"]].set_axis(raw.columns, axis=1)
            target = raw * league_eff / factors.fillna(league_eff)
            # Keep both ratings anchored to the same possession-weighted league baseline.
            average = (target * weights).sum() / weights.where(target.notna()).sum()
            target = target * (league_eff / average.where(average.gt(0))).fillna(1)
            updated = (adjusted + target) / 2
            max_change = (updated - adjusted).abs().max().max()
            adjusted = updated
            if max_change < tolerance:
                print(f"{scope.capitalize()} efficiency converged after {iteration} iterations.")
                break
        else:
            print(f"Warning: {scope} efficiency reached {max_iterations} iterations "
                  f"(last change {max_change:.6f}).")

    season[f"{scope}_adj_oe"] = adjusted["oe"]
    season[f"{scope}_adj_de"] = adjusted["de"]
    season[f"{scope}_adj_net_eff"] = adjusted["oe"] - adjusted["de"]
    sos = opponent_average(adjusted.assign(net=adjusted["oe"] - adjusted["de"]))
    season[f"{scope}_off_sos"] = sos["oe"]
    season[f"{scope}_def_sos"] = sos["de"]
    season[f"{scope}_sos_net"] = sos["net"]


def compile_teams(folder, roster, aliases):
    totals = ["full_points", "full_possessions", "competitive_points", "competitive_possessions"]
    keys = [*GAME_KEYS, "team"]
    games = read_table(folder, "team_game_stats.csv", keys + totals, keys)
    if not games.groupby(GAME_KEYS).size().eq(2).all():
        raise ValueError("Team efficiency requires two team rows per contest.")
    league_season = games[["league", "season"]].drop_duplicates()
    if len(league_season) != 1:
        raise ValueError("Use one league and season per rollup folder.")
    games = select_d1_games(games, aliases)
    opponents = games[GAME_KEYS + ["team"] + totals].rename(
        columns={"team": "opponent", **{col: f"opponent_{col}" for col in totals}}
    )
    paired = games.merge(opponents, on=GAME_KEYS).query("team != opponent")
    paired = paired.assign(
        wins=paired["full_points"].gt(paired["opponent_full_points"]),
        losses=paired["full_points"].lt(paired["opponent_full_points"]),
    )
    aggregate = paired.groupby(["league", "season", "team"])
    season = aggregate[totals + [f"opponent_{col}" for col in totals]].sum(min_count=1)
    season.insert(0, "games", aggregate.size())
    season[["wins", "losses"]] = aggregate[["wins", "losses"]].sum()
    for scope in ("full", "competitive"):
        season[f"{scope}_off_eff"] = 100 * ratio(season[f"{scope}_points"], season[f"{scope}_possessions"])
        season[f"{scope}_def_eff"] = 100 * ratio(
            season[f"opponent_{scope}_points"], season[f"opponent_{scope}_possessions"]
        )
        season[f"{scope}_net_eff"] = season[f"{scope}_off_eff"] - season[f"{scope}_def_eff"]
        adjust_efficiencies(
            season,
            paired.loc[paired[f"{scope}_possessions"].gt(0) &
                       paired[f"opponent_{scope}_possessions"].gt(0)],
            scope,
        )
    season = roster.merge(league_season, how="cross").merge(
        season.reset_index(), on=["league", "season", "team"], how="left", validate="one_to_one"
    )
    count_columns = ["games", "wins", "losses"]
    season[count_columns] = season[count_columns].fillna(0).astype(int)
    season["record"] = season["wins"].astype(str) + "-" + season["losses"].astype(str)
    zero_games = season["games"].eq(0).sum()
    if zero_games:
        print(f"{zero_games} roster teams have no qualifying games. Check team names or source_team aliases.")
    columns = ["league", "season", *roster.columns, "record", *count_columns]
    season = season[columns + [column for column in season if column not in columns]]
    return season.sort_values("competitive_adj_net_eff", ascending=False), games[keys]


def compile_players(folder, eligible_team_games, aliases):
    keys = [*GAME_KEYS, "team", "player"]
    games = read_table(folder, "player_box_scores.csv", keys + PLAYER_TOTALS, keys)
    games["team"] = team_key(games["team"]).map(aliases)
    games = games.merge(eligible_team_games, on=[*GAME_KEYS, "team"], validate="many_to_one")
    games = games.loc[games["player"].str.strip().str.casefold().ne("team")]
    aggregate = games.groupby(["league", "season", "team", "player"])
    season = aggregate[PLAYER_TOTALS].sum(min_count=1)
    season.insert(0, "games", aggregate.size())
    season.insert(1, "games_with_minutes", aggregate["seconds_played"].count())
    season.insert(2, "games_with_on_court_stats", aggregate["plus_minus"].count())
    season["minutes"] = season["seconds_played"] / 60
    season["mpg"] = ratio(season["minutes"], season["games_with_minutes"])
    season["on_court_possessions"] = season["off_possessions"] + season["def_possessions"]
    season["plus_minus_per_game"] = ratio(season["plus_minus"], season["games_with_on_court_stats"])
    for per_game, total in {
        "ppg": "points", "apg": "assists", "rpg": "total_rebounds",
        "spg": "steals", "bpg": "blocks", "tpg": "turnovers",
    }.items():
        season[per_game] = ratio(season[total], season["games"])
    for label, made, attempted in [
        ("fg_pct", "fgm", "fga"), ("fg2_pct", "fg2m", "fg2a"),
        ("fg3_pct", "fg3m", "fg3a"), ("ft_pct", "ft_made", "ft_attempts"),
    ]:
        season[label] = 100 * ratio(season[made], season[attempted])
    return season.reset_index().sort_values(["ppg", "games", "player"], ascending=[False, False, True])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Season batch output folder, such as sportsdataverse_pbp/mbb/2027")
    parser.add_argument("--d1-teams", type=Path, required=True,
                        help="League and season Division I roster CSV with team and optional source_team columns")
    args = parser.parse_args()
    try:
        roster, aliases = load_d1_roster(args.d1_teams)
        team_stats, eligible_team_games = compile_teams(args.folder, roster, aliases)
        tables = {
            "team_season_stats.csv": team_stats,
            "player_season_stats.csv": compile_players(args.folder, eligible_team_games, aliases),
        }
        for filename, frame in tables.items():
            path = args.folder / filename
            temporary = path.with_suffix(".tmp")
            frame.to_csv(temporary, index=False, encoding="utf-8-sig", float_format="%.6f")
            temporary.replace(path)
            print(f"{len(frame):,} rows written to {path}")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
