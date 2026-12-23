"""Project college basketball scores from Agrest Analytics' team season rollup."""

import argparse
import csv
import math
import random
import re
from dataclasses import dataclass
from pathlib import Path


DEFAULT_MATCHUPS = (("Illinois", "Utah St"), ("Illinois", "Alcorn St"))
SITE_MARGIN = {"neutral": 0.0, "home": 3.0, "away": -3.0}
SIMULATIONS_PER_MATCHUP = 1_000
# Initial standard deviations pending calibration against historical forecast errors.
PACE_SD = 4.0
EFFICIENCY_SD = 16.0  # Points per 100 possessions.
REQUIRED_COLUMNS = {
    "team", "games", "full_adj_oe", "full_adj_de",
    "full_points", "full_possessions", "opponent_full_possessions",
}


@dataclass(frozen=True)
class TeamRating:
    name: str
    offense: float
    defense: float
    pace: float


def team_key(name):
    return " ".join(re.findall(r"\w+", name.casefold()))


def state_key(name):
    key = team_key(name)
    if key == "alcorn":
        return "alcorn state"
    if key.endswith(" st"):
        return key.removesuffix(" st") + " state"
    return key


def positive_number(value):
    if value is None or not value.strip():
        return None
    number = float(value)
    return number if math.isfinite(number) and number > 0 else None


def load_ratings(path):
    """Read team ratings and calculate season-wide efficiency and pace."""
    ratings = {}
    total_points = total_possessions = 0.0
    pace_possessions = team_games = 0.0
    snapshots = set()

    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = csv.DictReader(handle)
        missing = REQUIRED_COLUMNS - set(rows.fieldnames or ())
        if missing:
            raise ValueError(f"Missing ratings columns: {', '.join(sorted(missing))}")

        for row in rows:
            snapshots.add((row.get("league"), row.get("season")))
            if len(snapshots) > 1:
                raise ValueError("Use a ratings CSV for a single league and season.")

            name = (row["team"] or "").strip()
            games = positive_number(row["games"])
            if not games:
                continue

            possessions = positive_number(row["full_possessions"])
            opponent_possessions = positive_number(row["opponent_full_possessions"])
            points = float(row["full_points"] or "nan")
            if not possessions or not math.isfinite(points) or points < 0:
                raise ValueError(f"{name} has invalid full-game points or possessions.")
            total_points += points
            total_possessions += possessions

            if opponent_possessions is None:
                continue
            average_possessions = (possessions + opponent_possessions) / 2
            pace_possessions += average_possessions
            team_games += games

            offense = positive_number(row["full_adj_oe"])
            defense = positive_number(row["full_adj_de"])
            if not (name and offense and defense):
                continue
            pace = average_possessions / games
            key = team_key(name)
            if key in ratings:
                raise ValueError(f"Duplicate team in ratings: {name}")
            ratings[key] = TeamRating(name, offense, defense, pace)

    if not ratings or total_points <= 0:
        raise ValueError("The ratings CSV has no usable team ratings.")
    return ratings, 100 * total_points / total_possessions, pace_possessions / team_games


def find_team(name, ratings):
    exact = ratings.get(team_key(name))
    if exact:
        return exact
    matches = [team for team in ratings.values() if state_key(team.name) == state_key(name)]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise ValueError(f"Ambiguous team name {name!r}. Use the name from the CSV.")
    raise ValueError(f"No usable rating for {name!r}. Check the team name and games played.")


def project_score(team_a, team_b, league_efficiency, league_pace, site="neutral"):
    """Return unrounded expected points for both teams and shared possessions."""
    possessions = team_a.pace * team_b.pace / league_pace
    scoring_scale = possessions / (100 * league_efficiency)
    # Split the margin adjustment to keep the expected combined score fixed.
    home_adjustment = SITE_MARGIN[site] / 2
    return (
        team_a.offense * team_b.defense * scoring_scale + home_adjustment,
        team_b.offense * team_a.defense * scoring_scale - home_adjustment,
        possessions,
    )


def simulate_final(points_a, points_b, possessions, rng):
    """Sample shared pace and each team's efficiency around the forecast."""
    efficiency_a = 100 * points_a / possessions
    efficiency_b = 100 * points_b / possessions

    def sample_points(mean, standard_deviation):
        points = rng.gauss(mean, standard_deviation)
        return max(0, math.floor(points + 0.5))

    pace = max(1.0, rng.gauss(possessions, PACE_SD))
    score_a = sample_points(efficiency_a * pace / 100, EFFICIENCY_SD * pace / 100)
    score_b = sample_points(efficiency_b * pace / 100, EFFICIENCY_SD * pace / 100)
    overtimes = 0
    while score_a == score_b:
        overtimes += 1
        score_a += sample_points(efficiency_a * pace / 800, 3.0)
        score_b += sample_points(efficiency_b * pace / 800, 3.0)

    return score_a, score_b, overtimes


def summarize_matchup(team_a, team_b, league_efficiency, league_pace, site, rng):
    """Return winner-first scores and the number of wins by the first input team."""
    points_a, points_b, possessions = project_score(
        team_a, team_b, league_efficiency, league_pace, site
    )
    total_a = total_b = wins_a = 0
    for _ in range(SIMULATIONS_PER_MATCHUP):
        score_a, score_b, _ = simulate_final(points_a, points_b, possessions, rng)
        total_a += score_a
        total_b += score_b
        wins_a += score_a > score_b

    a_wins = (total_a, wins_a) >= (total_b, SIMULATIONS_PER_MATCHUP - wins_a)
    winner_total, runner_up_total = (total_a, total_b) if a_wins else (total_b, total_a)
    winner_score = math.floor(winner_total / SIMULATIONS_PER_MATCHUP + 0.5)
    runner_up_score = math.floor(runner_up_total / SIMULATIONS_PER_MATCHUP + 0.5)
    if winner_score == runner_up_score:
        winner_score += 1
    return a_wins, winner_score, runner_up_score, wins_a


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--season", type=int, default=2027, help="season ending year for the default file")
    parser.add_argument("--league", choices=("mbb", "wbb"), default="mbb")
    parser.add_argument("--ratings", type=Path, help="path to team_season_stats.csv")
    parser.add_argument("--seed", type=int, help="random seed for repeatable simulations")
    parser.add_argument(
        "--matchup", nargs=2, action="append", metavar=("TEAM_A", "TEAM_B"),
        help="two team names, repeat to project several games",
    )
    parser.add_argument(
        "--site", choices=tuple(SITE_MARGIN), action="append",
        help="site from the first team's perspective (default: neutral); "
             "supply once for all matchups or once per matchup in order",
    )
    args = parser.parse_args()
    if args.league == "wbb" and args.matchup is None:
        parser.error("Supply at least one --matchup for WBB.")
    matchups = args.matchup or DEFAULT_MATCHUPS
    sites = args.site or ["neutral"]
    if len(sites) == 1:
        sites *= len(matchups)
    elif len(sites) != len(matchups):
        parser.error("Supply one --site for all games or one --site per matchup.")
    path = args.ratings or (
        Path(__file__).resolve().parent / "sportsdataverse_pbp" / args.league
        / str(args.season) / "team_season_stats.csv"
    )

    try:
        ratings, league_efficiency, league_pace = load_ratings(path)
        rng = random.Random(args.seed)
        projections = []
        for (name_a, name_b), site in zip(matchups, sites):
            team_a = find_team(name_a, ratings)
            team_b = find_team(name_b, ratings)
            if team_a == team_b:
                raise ValueError(f"Choose two different teams for {team_a.name}.")
            a_wins, winner_score, runner_up_score, wins_a = summarize_matchup(
                team_a, team_b, league_efficiency, league_pace, site, rng
            )
            venues = {
                "neutral": "neutral court",
                "home": f"at {team_a.name}",
                "away": f"at {team_b.name}",
            }
            winner, runner_up = (team_a, team_b) if a_wins else (team_b, team_a)
            winner_wins = wins_a if a_wins else SIMULATIONS_PER_MATCHUP - wins_a
            runner_up_wins = SIMULATIONS_PER_MATCHUP - winner_wins
            projections.append(
                f"{winner.name} {winner_score} ({winner_wins / SIMULATIONS_PER_MATCHUP:.1%} win), "
                f"{runner_up.name} {runner_up_score} ({runner_up_wins / SIMULATIONS_PER_MATCHUP:.1%} win) "
                f"[{venues[site]}]"
            )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    print(f"Average final scores and win rates ({SIMULATIONS_PER_MATCHUP:,} simulations per matchup)")
    print("\n".join(projections))


if __name__ == "__main__":
    main()
