"""Compare 40/60 team rankings with possession-based shrinkage toward average."""

import argparse
from pathlib import Path
from tempfile import NamedTemporaryFile

from compile_season_stats import compile_teams, load_d1_roster


def export_shrinkage(folder, roster_path):
    roster, aliases = load_d1_roster(roster_path)
    teams, _ = compile_teams(folder, roster, aliases)
    fields = ["competitive_adj_net_eff", "full_adj_net_eff", "competitive_possessions",
              "opponent_competitive_possessions"]
    rated = teams.dropna(subset=fields).copy()
    # Each side gets its own possession count. Average the two for a per-team sample size.
    sample = (rated.competitive_possessions + rated.opponent_competitive_possessions) / 2
    rated = rated.loc[sample.gt(0)]
    sample = sample.loc[rated.index]
    if rated.empty:
        raise ValueError("No teams have both ratings and a positive competitive possession count.")
    if len(rated) < len(teams):
        print(f"Excluded {len(teams) - len(rated)} teams missing a rating or possession sample.")

    metadata = ["team", "conference", "league", "season", "record", "games"]
    result = rated[[field for field in metadata if field in rated]].copy()
    result["competitive_sample"] = sample
    net = 0.4 * rated.competitive_adj_net_eff + 0.6 * rated.full_adj_net_eff
    for prior in (0, 100, 250, 500, 1000):
        score = f"net_prior_{prior}"
        rank = f"rank_prior_{prior}"
        # A league-average offense and defense imply a net efficiency of zero.
        result[score] = net * (sample / (sample + prior))
        order = result.sort_values([score, "team"], ascending=[False, True]).index
        result.loc[order, rank] = range(1, len(order) + 1)
        result[rank] = result[rank].astype(int)

    output = folder / "team_ranking_shrinkage.csv"
    with NamedTemporaryFile(dir=folder, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        result.sort_values("rank_prior_0").to_csv(
            temporary, index=False, encoding="utf-8-sig", float_format="%.6f"
        )
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"{len(result):,} teams with five ranking variants written to {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Experiment folder with team_game_stats.csv")
    parser.add_argument("--d1-teams", type=Path, required=True)
    args = parser.parse_args()
    try:
        export_shrinkage(args.folder, args.d1_teams)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
