"""Fit one season of competitive-possession adjusted plus-minus (CREST).

Input is CSV or Parquet with one row per actual possession. Required columns:
game_id, possession_id, points, competitive, d1_vs_d1, stable_lineup,
off_player_1 through off_player_5, def_player_1 through def_player_5.
Player IDs must be stable across games. Use one league and season per input.
Optional offense_site is home, away, or neutral, from the offense's perspective.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd
from scipy.sparse import csr_matrix
from sklearn.linear_model import Ridge


OFFENSE = [f"off_player_{i}" for i in range(1, 6)]
DEFENSE = [f"def_player_{i}" for i in range(1, 6)]
PLAYERS = OFFENSE + DEFENSE
KEYS = ["game_id", "possession_id"]
FLAGS = ["competitive", "d1_vs_d1", "stable_lineup"]
REQUIRED = KEYS + ["points"] + FLAGS + PLAYERS
SITE_VALUES = {"home": 1, "away": -1, "neutral": 0}


def load_possessions(path: Path) -> pd.DataFrame:
    if path.suffix.lower() == ".parquet":
        frame = pd.read_parquet(path)
    elif path.suffix.lower() == ".csv":
        frame = pd.read_csv(path, dtype={col: "string" for col in KEYS + PLAYERS})
    else:
        raise ValueError("Input must be a .csv or .parquet possession file.")

    missing = [col for col in REQUIRED if col not in frame]
    if missing:
        raise ValueError("Missing input columns: " + ", ".join(missing))
    for column in ("league", "season"):
        if column in frame and frame[column].nunique(dropna=False) != 1:
            raise ValueError(f"Run a separate fit for each {column}.")

    for column in KEYS + PLAYERS:
        frame[column] = frame[column].astype("string").str.strip().replace("", pd.NA)
    if frame[KEYS].isna().any().any() or frame.duplicated(KEYS).any():
        raise ValueError("Each possession needs a unique, nonblank game_id and possession_id.")

    for column in FLAGS:
        values = frame[column].astype("string").str.strip().str.lower()
        flags = values.map({"true": True, "false": False, "1": True, "0": False})
        if flags.isna().any():
            raise ValueError(f"{column} must contain true/false or 1/0.")
        frame[column] = flags.astype(bool)
    return frame


def game_possessions(
    game_codes: np.ndarray, player_codes: np.ndarray, shape: tuple[int, int],
    weights: np.ndarray | None = None,
) -> csr_matrix:
    game_rows = np.broadcast_to(game_codes[:, None], player_codes.shape)
    present = player_codes >= 0
    values = np.ones(present.sum(), dtype=np.int32) if weights is None else weights[present]
    return csr_matrix(
        (values, (game_rows[present], player_codes[present])),
        shape=shape,
    )


def team_rating_effects(
    possessions: pd.DataFrame, ratings: pd.DataFrame,
) -> tuple[np.ndarray, np.ndarray]:
    """Map team efficiency to per-possession offensive and defensive effects."""
    efficiencies = ["competitive_adj_oe", "competitive_adj_de"]
    for field in ("league", "season"):
        if field in possessions and field in ratings:
            if set(possessions[field].dropna().astype(str)) != set(ratings[field].dropna().astype(str)):
                raise ValueError(f"Team ratings must match the possession file's {field}.")

    def team_key(names: pd.Series) -> pd.Series:
        return (names.astype("string").str.normalize("NFKC").str.casefold()
                .str.split().str.join(" ").fillna(""))

    aliases = [ratings.assign(team_key=team_key(ratings["team"]))]
    if "source_team" in ratings:
        aliases.append(ratings.assign(team_key=team_key(ratings["source_team"])))
    lookup = pd.concat(aliases)[["team_key", *efficiencies]].drop_duplicates()
    lookup = lookup.loc[lookup["team_key"].ne("")].set_index("team_key")
    if not lookup.index.is_unique:
        raise ValueError("Team ratings contain conflicting team aliases.")

    team_columns = ["offense_team", "defense_team"]
    if any(column not in possessions for column in team_columns):
        raise ValueError("Schedule adjustment requires offense_team and defense_team in the possession export.")
    attack = team_key(possessions["offense_team"])
    guard = team_key(possessions["defense_team"])
    oe = pd.to_numeric(attack.map(lookup[efficiencies[0]]), errors="coerce")
    de = pd.to_numeric(guard.map(lookup[efficiencies[1]]), errors="coerce")
    valid_oe = np.isfinite(oe.to_numpy(dtype=float, na_value=np.nan))
    valid_de = np.isfinite(de.to_numpy(dtype=float, na_value=np.nan))
    if not valid_oe.all() or not valid_de.all():
        missing = sorted(set(attack[~valid_oe]) | set(guard[~valid_de]))
        raise ValueError("Missing competitive team ratings for: " + ", ".join(missing))

    # Center each side on the teams' exposure in this fit. Positive defense
    # means holding opponents below the possession-weighted baseline.
    return ((oe.to_numpy(dtype=float) - oe.mean()) / 100,
            (de.mean() - de.to_numpy(dtype=float)) / 100)


def fit_season(
    frame: pd.DataFrame, alpha: float, qualification: int,
    team_ratings: pd.DataFrame | None = None,
    *,
    player_priors: pd.DataFrame | None = None,
    competitive_only: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame, int]:
    if team_ratings is not None and player_priors is not None:
        raise ValueError("Choose either team ratings or player priors for the ridge fit.")
    d1 = frame.loc[frame["d1_vs_d1"]]
    usable = d1["stable_lineup"].to_numpy(copy=True)
    if competitive_only:
        usable &= d1["competitive"].to_numpy()
    if not usable.any():
        raise ValueError("No eligible D1-vs-D1 possessions with stable lineups.")

    lineup_values = d1[PLAYERS].to_numpy().ravel()
    player_codes, player_ids = pd.factorize(lineup_values, sort=True)
    player_codes = player_codes.reshape(-1, 10)
    lineups = player_codes[usable]
    sorted_lineups = np.sort(lineups, axis=1)
    invalid = (sorted_lineups[:, 0] < 0) | (
        sorted_lineups[:, 1:] == sorted_lineups[:, :-1]
    ).any(axis=1)
    if invalid.any():
        raise ValueError(f"{invalid.sum():,} eligible possessions lack ten distinct player IDs.")

    points = pd.to_numeric(d1.loc[usable, "points"], errors="coerce").to_numpy(dtype=float)
    if not (np.isfinite(points) & (points >= 0) & (points == np.floor(points))).all():
        raise ValueError("Eligible possessions need nonnegative whole-number points.")

    n_players = len(player_ids)
    n_possessions = len(lineups)
    columns = lineups.copy()
    columns[:, 5:] += n_players
    values = np.broadcast_to([1.0] * 5 + [-1.0] * 5, columns.shape)
    width = 2 * n_players
    if "offense_site" in d1:
        sites = d1.loc[usable, "offense_site"].astype("string").str.strip().str.lower()
        venue = sites.map(SITE_VALUES)
        if venue.isna().any():
            raise ValueError("offense_site must be home, away, or neutral.")
        columns = np.column_stack((columns, np.full(n_possessions, width)))
        values = np.column_stack((values, venue.to_numpy(dtype=float)))
        width += 1

    row_offsets = np.arange(n_possessions + 1) * columns.shape[1]
    design = csr_matrix((values.ravel(), columns.ravel(), row_offsets),
                        shape=(n_possessions, width))
    design.eliminate_zeros()
    target = points
    prior_coefficients = None
    if team_ratings is not None:
        team_offense, team_defense = team_rating_effects(d1.loc[usable], team_ratings)
        target = points - (team_offense - team_defense)
    if player_priors is not None:
        # Fit deviations from the player priors in points per possession.
        # Ridge on those deviations gives a Gaussian-prior MAP estimate.
        aligned = player_priors.reindex(player_ids, fill_value=0.0)
        prior_coefficients = aligned[["offensive_prior", "defensive_prior"]].to_numpy().T.ravel()
        target = points - design[:, :2 * n_players] @ (prior_coefficients / 100)
    model = Ridge(alpha=alpha, solver="lsqr", tol=1e-8).fit(design, target)

    off_count = np.bincount(lineups[:, :5].ravel(), minlength=n_players)
    def_count = np.bincount(lineups[:, 5:].ravel(), minlength=n_players)
    coefficients = 100 * model.coef_[:2 * n_players]
    if prior_coefficients is not None:
        coefficients += prior_coefficients
    offense, defense = np.split(coefficients, 2)
    if team_ratings is not None:
        # The possession-level offset is the sum of these five equal shares.
        # The ridge coefficients then restore individual lineup deviations.
        for rating, effect, lineup, count in (
            (offense, team_offense, lineups[:, :5], off_count),
            (defense, team_defense, lineups[:, 5:], def_count),
        ):
            prior = np.bincount(lineup.ravel(), weights=np.repeat(effect, 5), minlength=n_players)
            rating += np.divide(20 * prior, count, out=np.zeros(n_players), where=count > 0)
    offense -= np.average(offense, weights=off_count)
    defense -= np.average(defense, weights=def_count)
    offense[off_count == 0] = np.nan
    defense[def_count == 0] = np.nan
    total = off_count + def_count
    crest = offense + defense
    season = pd.DataFrame({
        "player_id": player_ids,
        "crest": crest,
        "clip_volume": (offense * off_count + defense * def_count) / 100,
        "offensive_crest": offense,
        "defensive_crest": defense,
        "offensive_possessions": off_count,
        "defensive_possessions": def_count,
        "competitive_possessions": total,
        "qualified": (total >= qualification) & np.isfinite(crest),
    }).sort_values(["crest", "competitive_possessions", "player_id"], ascending=[False, False, True])

    game_codes, game_ids = pd.factorize(d1["game_id"], sort=True)
    shape = (len(game_ids), n_players)
    appearances = game_possessions(game_codes, player_codes, shape)
    offense_by_game = game_possessions(game_codes[usable], lineups[:, :5], shape)
    defense_by_game = game_possessions(game_codes[usable], lineups[:, 5:], shape)
    # Each scoring possession adds points to all five offensive players
    # and subtracts the same points from all five defending players.
    signs = np.array([1] * 5 + [-1] * 5)
    signed_points = points.astype(np.int64)[:, None] * signs
    plus_minus_by_game = game_possessions(game_codes[usable], lineups, shape, signed_points)
    season_plus_minus = pd.Series(
        np.asarray(plus_minus_by_game.sum(axis=0)).ravel(), index=player_ids, dtype="Int64"
    )
    season["raw_plus_minus"] = season["player_id"].map(season_plus_minus).mask(
        season["competitive_possessions"].eq(0)
    )
    games, players = appearances.nonzero()
    game_off = np.asarray(offense_by_game[games, players]).ravel()
    game_def = np.asarray(defense_by_game[games, players]).ravel()
    game_log = pd.DataFrame({
        "game_id": np.asarray(game_ids)[games],
        "player_id": player_ids[players],
        "offensive_possessions": game_off,
        "defensive_possessions": game_def,
        "competitive_possessions": game_off + game_def,
        "raw_plus_minus": pd.array(
            np.asarray(plus_minus_by_game[games, players]).ravel(), dtype="Int64"
        ),
    })
    game_log.loc[game_log["competitive_possessions"].eq(0), "raw_plus_minus"] = pd.NA
    return season, game_log, n_possessions


def write_csv(frame: pd.DataFrame, path: Path) -> None:
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as temp:
        temporary = Path(temp.name)
    try:
        frame.to_csv(temporary, index=False, float_format="%.4f")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def print_ratings(season: pd.DataFrame) -> None:
    def display_name(player_id: str) -> str:
        if player_id.startswith("["):
            try:
                key = json.loads(player_id)
            except ValueError:
                return player_id
            if isinstance(key, list) and len(key) == 2 and all(isinstance(part, str) for part in key):
                team, name = key
                return f"{name} ({team.title()})"
        return player_id

    names = season["player_id"].map(display_name)
    if "player_name" in season:
        supplied = season["player_name"].str.strip().replace("", pd.NA)
        names = supplied.fillna(names)

    ratings = season[["crest", "offensive_crest", "defensive_crest", "clip_volume",
                      "raw_plus_minus", "competitive_possessions"]].copy()
    ratings.columns = ["CLIP", "Offense", "Defense", "CLIP Volume", "Raw +/-", "Possessions"]
    ratings.insert(0, "Player", names)
    print("\nCLIP PLAYER RATINGS (rates per 100 possessions, volume in points)")
    print(ratings.to_string(index=False, na_rep="—", float_format=lambda value: f"{value:+.2f}"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, default=Path("crest_results"))
    parser.add_argument("--alpha", type=float, default=700, help="Ridge strength (default: pilot value).")
    parser.add_argument("--min-possessions", type=int, default=300,
                        help="Leaderboard qualification only. All players still appear in the CSV.")
    parser.add_argument("--rank-by", choices=("rate", "volume"), default="rate",
                        help="Rank the player output by CLIP rate or cumulative CLIP Volume.")
    parser.add_argument("--team-ratings", type=Path,
                        help="Use competitive adjusted efficiencies from team_season_stats.csv.")
    parser.add_argument("--player-names", type=Path,
                        help="Optional CSV containing one player_id and player_name per player.")
    args = parser.parse_args()
    if not np.isfinite(args.alpha) or args.alpha <= 0 or args.min_possessions < 1:
        parser.error("--alpha must be positive and finite and --min-possessions must be at least 1.")

    try:
        possessions = load_possessions(args.input)
        team_ratings = pd.read_csv(args.team_ratings) if args.team_ratings else None
        season, game_log, used = fit_season(
            possessions, args.alpha, args.min_possessions, team_ratings
        )
        if args.player_names:
            names = pd.read_csv(args.player_names, dtype="string")[["player_id", "player_name"]]
            names["player_id"] = names["player_id"].str.strip()
            season = season.merge(names, on="player_id", how="left", validate="one_to_one")
            game_log = game_log.merge(names, on="player_id", how="left", validate="many_to_one")
        if args.rank_by == "volume":
            season = season.sort_values(
                ["clip_volume", "crest", "competitive_possessions", "player_id"],
                ascending=[False, False, False, True],
            )
        args.output_dir.mkdir(parents=True, exist_ok=True)
        write_csv(season, args.output_dir / "crest_player_ratings.csv")
        write_csv(game_log, args.output_dir / "crest_player_games.csv")
    except (ImportError, KeyError, OSError, ValueError) as exc:
        parser.exit(1, f"CREST fit failed: {exc}\n")

    if args.team_ratings:
        print("Schedule adjustment: competitive team efficiencies plus player lineup effects.")
    qualified = season.loc[season["qualified"], "crest"]
    print(f"Fit {used:,} competitive possessions across "
          f"{game_log.loc[game_log['competitive_possessions'].gt(0), 'game_id'].nunique():,} games.")
    print(f"Exported {len(season):,} players and {len(game_log):,} player-game rows.")
    if not qualified.empty:
        middle = qualified.between(-5, 5).mean()
        print(f"{len(qualified):,} qualified players | {middle:.1%} between -5 and +5 | alpha={args.alpha:g}")

    top_players = season.loc[season["qualified"]].head(20)
    if top_players.empty:
        print(f"No players qualify with at least {args.min_possessions:,} competitive possessions.")
    else:
        ranked_by = "CLIP Volume" if args.rank_by == "volume" else "CLIP rate"
        print(f"Top {len(top_players)} qualified players by {ranked_by}")
        print_ratings(top_players)


if __name__ == "__main__":
    main()
