"""Print one team's player roles and count every assigned role in the season."""

import argparse
import math
import re
from collections import Counter
from pathlib import Path

import pandas as pd

from compile_season_stats import ratio, team_key


MIN_POSSESSIONS = 200
GUARD_MAX_INCHES = 77
CENTER_MIN_INCHES = 83
FALLBACK_ROLES = ("Guard", "Forward", "Center")
STAT_ROLES = (
    "Disruptor", "Volume Shooter", "Lead Guard", "Scoring Guard", "Scoring Wing",
    "Connector Wing", "Three-and-D Wing", "Interior Finisher", "Stretch Big",
    "Playmaking Big", "Offensive Rebounder", "Rim Protector",
)
IDENTITY = ["team_key", "player_key"]


def read_stats(path, required):
    frame = pd.read_csv(path, encoding="utf-8-sig")
    missing = set(required) - set(frame.columns)
    if missing:
        raise ValueError(f"{path.name} is missing: {', '.join(sorted(missing))}")
    return frame


def identify(frame, path, fields, *, season_totals=False):
    frame = frame[["team", "player", *fields]].copy()
    frame = frame.assign(team_key=team_key(frame.team), player_key=team_key(frame.player))
    valid = frame[IDENTITY].fillna("").ne("").all(axis=1)
    if not valid.all():
        print(f"{path.name}: ignored {(~valid).sum():,} rows with a blank team or player.")
    frame = frame.loc[valid]
    duplicate = frame.duplicated(IDENTITY, keep=False)
    if not duplicate.any():
        return frame

    unique_rows = frame.loc[~duplicate].to_dict("records")
    for _, group in frame.loc[duplicate].groupby(IDENTITY, sort=False):
        row = group.iloc[0].to_dict()
        disputed = []
        for field in fields:
            values = group[field].dropna().unique()
            if len(values) <= 1:
                row[field] = values[0] if len(values) else None
            else:
                row[field] = None
                disputed.append(field)
        if disputed:
            action = "player excluded to avoid double-counting season totals" if season_totals else "conflicting fields left blank"
            print(f"{path.name}: {row['team']} | {row['player']} — {', '.join(disputed)} ({action}).")
        if not disputed or not season_totals:
            unique_rows.append(row)
    collapsed = frame.loc[duplicate, IDENTITY].drop_duplicates().shape[0]
    print(f"{path.name}: checked {collapsed:,} repeated team/player keys.")
    return pd.DataFrame(unique_rows, columns=frame.columns)


def height_inches(value):
    if pd.isna(value):
        return None
    value = str(value).strip()
    if re.fullmatch(r"\d+(?:\.0+)?", value):
        inches = int(float(value))
        return inches if 48 <= inches <= 96 else None
    match = re.fullmatch(r"""(\d)\s*[-'′]\s*(\d{1,2})\s*["″]?""", value)
    if match and int(match[2]) < 12:
        inches = int(match[1]) * 12 + int(match[2])
        return inches if 48 <= inches <= 96 else None
    return None


def load_inputs(folder, stats_path, roster_path):
    base_columns = ["team", "player", "points", "assists", "fgm", "fg3a", "fg3m",
                    "off_possessions", "on_court_possessions"]
    advanced_columns = ["usage", "ts_pct", "orb_pct", "drb_pct", "to_pct", "blk_pct", "stl_pct"]
    season_path = folder / "player_season_stats.csv"
    season = identify(read_stats(season_path, base_columns), season_path, base_columns[2:], season_totals=True)
    advanced = read_stats(stats_path, ["team", "player", *advanced_columns])
    use_roster = roster_path is not None and roster_path.is_file()
    if roster_path is not None and not use_roster:
        print(f"{roster_path}: roster file unavailable. Checking {stats_path.name} for height.")
    if not use_roster:
        if "height" not in advanced:
            advanced["height"] = None
        advanced["height"] = advanced.height.map(height_inches)
        advanced_columns.append("height")
    advanced = identify(advanced, stats_path, advanced_columns)
    players = season.merge(advanced[IDENTITY + advanced_columns], on=IDENTITY, how="left",
                           validate="one_to_one", indicator=True)
    unmatched = players["_merge"].ne("both").sum()
    if unmatched:
        print(f"Advanced stats missing for {unmatched:,} season players. Use exports from the same run.")
    if use_roster:
        roster = read_stats(roster_path, ["team", "player", "height"])
        roster["height"] = roster.height.map(height_inches)
        roster = identify(roster, roster_path, ["height"])
        players = players.merge(roster[IDENTITY + ["height"]], on=IDENTITY,
                                how="left", validate="one_to_one")
    team_stats = read_stats(folder / "team_season_stats.csv", ["team", "full_possessions"])
    possessions = team_stats.assign(team_key=team_key(team_stats.team)).set_index("team_key").full_possessions
    team_makes = players.groupby("team_key").fgm.sum(min_count=1)
    make_rate = ratio(team_makes, possessions.reindex(team_makes.index))
    teammate_makes = players.off_possessions * players.team_key.map(make_rate) - players.fgm
    players["assist_rate"] = ratio(players.assists, teammate_makes)
    players["assists_per_100"] = 100 * ratio(players.assists, players.off_possessions)
    players["points_per_100"] = 100 * ratio(players.points, players.off_possessions)
    players["threes_per_100"] = 100 * ratio(players.fg3a, players.off_possessions)
    players["three_pct"] = 100 * ratio(players.fg3m, players.fg3a)
    players["inches"] = players.height.map(height_inches)
    return players


def assign_roles(players):
    qualified = players.on_court_possessions.ge(MIN_POSSESSIONS)
    height = players.inches
    guards = qualified & height.le(GUARD_MAX_INCHES)
    wings = qualified & height.gt(GUARD_MAX_INCHES) & height.lt(CENTER_MIN_INCHES)
    bigs = qualified & height.ge(CENTER_MIN_INCHES)
    pool = players.loc[qualified]
    league_three = 100 * pool.fg3m.sum() / pool.fg3a.sum() if pool.fg3a.sum() > 0 else float("nan")
    candidates = {idx: [] for idx in players.index}

    def assess(role, cohort, thresholds, checks=()):
        eligible = cohort.copy()
        strength = pd.Series(0.0, index=players.index)
        for stat, fraction in thresholds:
            values = players.loc[cohort, stat].dropna()
            rank = values.rank(method="min", ascending=False)
            eligible &= rank.reindex(players.index).le(math.ceil(len(values) * fraction))
            strength = strength.add(values.rank(pct=True).reindex(players.index), fill_value=0)
        for check in checks:
            eligible &= check
        for idx in players.index[eligible]:
            candidates[idx].append((role, strength[idx] / len(thresholds)))

    def average(stat, cohort):
        return players.loc[cohort, stat].mean()

    def median(stat, cohort):
        return players.loc[cohort, stat].median()

    assess("Disruptor", qualified, [("stl_pct", .10)])
    assess("Volume Shooter", qualified, [("fg3a", .15)], [players.three_pct.ge(34)])
    assess("Lead Guard", guards, [("assist_rate", .20)], [players.usage.ge(average("usage", guards))])
    assess("Scoring Guard", guards, [("usage", .25), ("points_per_100", .25)],
           [players.ts_pct.ge(average("ts_pct", guards))])
    assess("Scoring Wing", wings, [("usage", .25), ("points_per_100", .25)],
           [players.ts_pct.ge(average("ts_pct", wings))])
    assess("Connector Wing", wings, [("assist_rate", .30)],
           [players.usage.lt(median("usage", wings)), players.to_pct.lt(median("to_pct", wings))])
    assess("Three-and-D Wing", wings, [("stl_pct", .25)],
           [players.threes_per_100.gt(average("threes_per_100", wings)),
            players.three_pct.gt(league_three), players.fg3a.ge(40)])
    assess("Stretch Big", bigs, [("threes_per_100", .25)],
           [players.three_pct.ge(league_three), players.fg3a.ge(40)])
    assess("Playmaking Big", bigs, [("assist_rate", .20)],
           [players.assists_per_100.gt(median("assists_per_100", bigs))])
    assess("Offensive Rebounder", qualified, [("orb_pct", .15)])
    assess("Rim Protector", bigs, [("blk_pct", .20)], [players.drb_pct.ge(median("drb_pct", bigs))])

    for idx, row in players.iterrows():
        roles = sorted(candidates[idx], key=lambda pair: (
            pair[0] not in STAT_ROLES[:2], -pair[1], STAT_ROLES.index(pair[0])
        ))
        names = [role for role, _ in roles]
        if "Volume Shooter" in names:
            names = [role for role in names if role != "Stretch Big"]
        if names:
            yield tuple(names[:2])
        elif pd.notna(row.inches):
            index = 0 if row.inches <= GUARD_MAX_INCHES else 1 if row.inches < CENTER_MIN_INCHES else 2
            yield (FALLBACK_ROLES[index],)
        else:
            yield ()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Season export folder containing the team and player season CSVs")
    parser.add_argument("--player-stats", type=Path, default=Path("player_stats.csv"))
    parser.add_argument("--roster", type=Path, help="CSV with team, player, and height")
    parser.add_argument("--team", default="Illinois")
    args = parser.parse_args()
    try:
        players = load_inputs(args.folder, args.player_stats, args.roster)
        players["roles"] = list(assign_roles(players))
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
    selected = players.loc[players.team_key.eq(team_key(pd.Series([args.team])).iloc[0])]
    if selected.empty:
        parser.exit(1, f"No season players found for {args.team}.\n")

    print(f"\n{args.team} player roles")
    for row in selected.sort_values(["on_court_possessions", "player"], ascending=[False, True]).itertuples():
        possessions = f"{row.on_court_possessions:,.1f}" if pd.notna(row.on_court_possessions) else "unknown"
        print(f"{row.player:<28} {' · '.join(row.roles) or 'Unassigned'} ({possessions} poss.)")

    nationwide = Counter(role for roles in players.roles for role in roles)
    local = Counter(role for roles in selected.roles for role in roles)
    print(f"\n{'Role':<23} {args.team:>10} {'All D-I':>10}")
    for role in (*STAT_ROLES, *FALLBACK_ROLES):
        print(f"{role:<23} {local[role]:>10,} {nationwide[role]:>10,}")
    print(f"{'Unassigned':<23} {selected.roles.map(lambda roles: not roles).sum():>10,} "
          f"{players.roles.map(lambda roles: not roles).sum():>10,}")
    missing_roster = players.inches.isna().sum()
    if missing_roster:
        print(f"Roster height missing for {missing_roster:,} players. Height-specific role counts may be lower.")
    print("Interior Finisher is pending verified at-rim shot data.")


if __name__ == "__main__":
    main()
