"""Export side-by-side team ranks from one set of parsed season games."""

import argparse
from pathlib import Path
from tempfile import NamedTemporaryFile

from compile_season_stats import compile_teams, load_d1_roster


def export_blends(folder, roster_path):
    roster, aliases = load_d1_roster(roster_path)
    teams, _ = compile_teams(folder, roster, aliases)
    competitive = "competitive_adj_net_eff"
    full = "full_adj_net_eff"
    comparable = teams.dropna(subset=[competitive, full]).copy()
    if comparable.empty:
        raise ValueError("No teams have both competitive and full-game adjusted net efficiency.")
    if len(comparable) < len(teams):
        print(f"Excluded {len(teams) - len(comparable)} teams missing one or both ratings.")

    metadata = ["team", "conference", "league", "season", "record", "games"]
    result = comparable[[field for field in metadata if field in comparable]].copy()
    baseline_order = None
    for label, weight in [
        ("100_competitive", 1.0),
        ("80_comp_20_full", 0.8),
        ("60_comp_40_full", 0.6),
        ("100_full", 0.0),
    ]:
        score = f"net_{label}"
        rank = f"rank_{label}"
        result[score] = weight * comparable[competitive] + (1 - weight) * comparable[full]
        order = result.sort_values([score, "team"], ascending=[False, True]).index
        result.loc[order, rank] = range(1, len(order) + 1)
        result[rank] = result[rank].astype(int)
        if baseline_order is None:
            baseline_order = order

    destination = folder / "team_ranking_blends.csv"
    with NamedTemporaryFile(dir=folder, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        result.loc[baseline_order].to_csv(temporary, index=False, encoding="utf-8-sig", float_format="%.6f")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"{len(result):,} teams with four ranking variants written to {destination}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Experiment folder with team_game_stats.csv")
    parser.add_argument("--d1-teams", type=Path, required=True)
    args = parser.parse_args()
    try:
        export_blends(args.folder, args.d1_teams)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
