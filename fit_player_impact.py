"""Estimate Agrest Analytics player impact from possession-level lineups.

Run with the CREST parser's lineup_possessions.parquet (or equivalent CSV).
Inputs must cover one league and one season. By default the model uses stable
competitive D1-vs-D1 possessions. --include-noncompetitive includes possessions
flagged as garbage time if their lineups are stable.

Optional priors CSV: player_id, offensive_prior, defensive_prior. Supply values
in points per 100 possessions, with positive defense meaning points prevented.
Players absent from that file start at zero. The fit shrinks player estimates
toward these priors. Without a file, the fit shrinks toward zero.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from fit_crest import fit_season, load_possessions, write_csv


PRIOR_COLUMNS = ["offensive_prior", "defensive_prior"]


def load_priors(path: Path) -> pd.DataFrame:
    priors = pd.read_csv(path, usecols=["player_id", *PRIOR_COLUMNS], dtype={"player_id": "string"})
    priors["player_id"] = priors["player_id"].str.strip()
    if priors["player_id"].isna().any() or priors["player_id"].eq("").any():
        raise ValueError("Player priors require nonblank player IDs.")
    if priors["player_id"].duplicated().any():
        raise ValueError("Player priors require unique player IDs.")
    priors[PRIOR_COLUMNS] = priors[PRIOR_COLUMNS].apply(pd.to_numeric, errors="coerce")
    if not np.isfinite(priors[PRIOR_COLUMNS].to_numpy(dtype=float)).all():
        raise ValueError("Both player priors must be finite numbers.")
    return priors.set_index("player_id")


def player_identity(player_id: str) -> tuple[str, str]:
    """Read the parser's team/player key and accept legacy plain-name IDs."""
    if player_id.startswith("["):
        try:
            key = json.loads(player_id)
        except ValueError:
            key = None
        if isinstance(key, list) and len(key) == 2 and all(isinstance(item, str) for item in key):
            return key[0], key[1]
    return "", player_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output-dir", type=Path, default=Path("player_impact"))
    parser.add_argument("--player-priors", type=Path)
    parser.add_argument("--alpha", type=float, default=700,
                        help="Ridge penalty. The default is inherited from the CREST pilot.")
    parser.add_argument("--min-possessions", type=int, default=300,
                        help="Total offensive plus defensive possessions for leaderboard eligibility.")
    parser.add_argument("--include-noncompetitive", action="store_true")
    args = parser.parse_args()
    if not np.isfinite(args.alpha) or args.alpha <= 0 or args.min_possessions < 1:
        parser.error("--alpha must be positive and finite and --min-possessions must be at least 1.")

    try:
        possessions = load_possessions(args.input)
        priors = load_priors(args.player_priors) if args.player_priors else None
        season, games, used = fit_season(
            possessions, args.alpha, args.min_possessions,
            player_priors=priors, competitive_only=not args.include_noncompetitive,
        )
        if priors is not None:
            active = season["competitive_possessions"].gt(0)
            matched = int(season.loc[active, "player_id"].isin(priors.index).sum())
            if not matched:
                raise ValueError("No prior player IDs match players in eligible possessions.")
            print(f"Player priors matched {matched:,} of {active.sum():,} players with eligible possessions.")

        season = season.rename(columns={
            "crest": "net_impact",
            "offensive_crest": "offensive_impact",
            "defensive_crest": "defensive_impact",
            "competitive_possessions": "possessions",
        })
        identities = pd.DataFrame(
            season["player_id"].map(player_identity).tolist(),
            index=season.index, columns=["team_key", "player_name"],
        )
        season = pd.concat([season, identities], axis=1)
        columns = [
            "player_id", "player_name", "team_key", "offensive_impact", "defensive_impact",
            "net_impact", "offensive_possessions", "defensive_possessions", "possessions", "qualified",
        ]
        for field in ("league", "season"):
            if field in possessions:
                season[field] = possessions[field].iloc[0]
                columns.append(field)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        output = args.output_dir / "player_impact_ratings.csv"
        write_csv(season[columns], output)
    except (ImportError, KeyError, OSError, ValueError) as exc:
        parser.exit(1, f"Player impact fit failed: {exc}\n")

    d1 = possessions["d1_vs_d1"]
    eligible_scope = d1 if args.include_noncompetitive else d1 & possessions["competitive"]
    games_used = games.loc[games["competitive_possessions"].gt(0), "game_id"].nunique()
    print(f"Fit {used:,} of {eligible_scope.sum():,} in-scope possessions across {games_used:,} games.")
    print(f"Excluded {(eligible_scope.sum() - used):,} in-scope possessions flagged as unstable.")
    print(f"Saved {len(season):,} players ({season['qualified'].sum():,} qualified) to {output}")


if __name__ == "__main__":
    main()
