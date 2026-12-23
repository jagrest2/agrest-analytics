"""Wins vs. Cutline, an Agrest résumé measure for completed D-I games."""

import argparse
import csv
import hashlib
import json
import random
import sqlite3
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import FileResponse

from project_matchups import load_ratings, project_score, simulate_final
from team_schedule import (
    CURRENT_SEASON, PROJECTION_SITES, ROOT, aliases_for, make_schedule,
    opponent_ranks, read_completed_games, read_scheduled_games, team_key, tier_records,
)

router = APIRouter()
FIRST_CUTLINE_RANK = 45
LAST_CUTLINE_RANK = 60
WAB_SIMULATIONS_PER_MATCHUP = 100
REVERSE_SITE = {"home": "away", "away": "home", "neutral": "neutral"}


def rated_teams(season):
    folder = ROOT / "sportsdataverse_pbp" / "mbb" / str(season)
    ratings_path = folder / "team_season_stats.csv"
    aliases = aliases_for(season)
    ratings, efficiency, pace = load_ratings(ratings_path)
    display = {}
    teams = {}
    for rating in ratings.values():
        name = aliases.get(team_key(rating.name), rating.name)
        key = team_key(name)
        if key in teams:
            raise ValueError(f"Multiple projection ratings match {name}.")
        display[key] = name
        teams[key] = rating
    return folder, aliases, display, teams, efficiency, pace


def reference_probability(reference, opponent, efficiency, pace, site):
    first, second = sorted((reference, opponent), key=lambda rating: rating.name)
    reference_first = reference == first
    first_site = site if reference_first else REVERSE_SITE[site]
    if first == second and site == "neutral":
        return 0.5
    wins = matchup_wins(first, second, efficiency, pace, first_site)
    probability = wins / WAB_SIMULATIONS_PER_MATCHUP
    return probability if reference_first else 1 - probability


@lru_cache(maxsize=32_768)
def matchup_wins(first, second, efficiency, pace, site):
    rng = random.Random(f"{first.name}|{second.name}|{site}")
    points_a, points_b, possessions = project_score(first, second, efficiency, pace, site)
    wins = 0
    for _ in range(WAB_SIMULATIONS_PER_MATCHUP):
        score_a, score_b, _ = simulate_final(points_a, points_b, possessions, rng)
        wins += score_a > score_b
    return wins


def cutline_members(folder, aliases, teams):
    ranks = opponent_ranks(folder / "team_season_stats.csv", aliases)
    members = [
        key for key, rank in sorted(ranks.items(), key=lambda pair: pair[1])
        if FIRST_CUTLINE_RANK <= rank <= LAST_CUTLINE_RANK and key in teams
    ]
    if not members:
        raise HTTPException(404, "No rated cutline teams are available for this season.")

    return ranks, members


def score_games(games, teams, members, efficiency, pace, today, probabilities):
    included_wins = 0
    included_games = 0
    expected_wins = 0.0
    omitted_finals = 0
    rows = []
    for game in games:
        final = game["result"] in ("W", "L")
        if not final and game["date"] < today.isoformat():
            continue
        opponent = teams.get(team_key(game["opponent"]))
        site = PROJECTION_SITES.get(game["site"])
        row = {field: game.get(field) for field in ("date", "opponent", "site", "result", "score", "contest_id", "schedule_game_id")}
        if opponent is None or site is None:
            row["unavailable"] = "Opponent has no usable D-I rating" if opponent is None else "Venue unavailable"
            omitted_finals += int(final)
            rows.append(row)
            continue
        matchup = (opponent.name, site)
        if matchup not in probabilities:
            probabilities[matchup] = sum(
                reference_probability(teams[member], opponent, efficiency, pace, site)
                for member in members
            ) / len(members)
        probability = probabilities[matchup]
        row.update(probability=probability, if_win=1 - probability, if_loss=-probability)
        if final:
            won = int(game["result"] == "W")
            row["contribution"] = won - probability
            included_wins += won
            included_games += 1
            expected_wins += probability
        rows.append(row)

    return rows, included_wins, expected_wins, included_games, omitted_finals


def project_remaining(rows, team_rating, teams, efficiency, pace, has_schedule, current_wab, included_games):
    remaining_wab = 0.0
    projected_games = 0
    omitted_upcoming = 0
    for row in rows:
        if row["result"] in ("W", "L"):
            continue
        if "unavailable" in row:
            omitted_upcoming += 1
            continue
        opponent = teams[team_key(row["opponent"])]
        probability = reference_probability(
            team_rating, opponent, efficiency, pace, PROJECTION_SITES[row["site"]]
        )
        row["team_win_probability"] = probability
        row["expected_contribution"] = probability - row["probability"]
        remaining_wab += row["expected_contribution"]
        projected_games += 1

    projected_wab = (
        current_wab + remaining_wab
        if has_schedule and (projected_games or (included_games and not omitted_upcoming))
        else None
    )
    return projected_wab, projected_games, omitted_upcoming


def calculate_cutline(team, season, include_projection=True):
    folder, aliases, display, teams, efficiency, pace = rated_teams(season)
    ranks, members = cutline_members(folder, aliases, teams)

    key = team_key(aliases.get(team_key(team), team))
    if key not in teams:
        raise HTTPException(422, "Choose a rated team from the list.")
    name = display[key]
    today = datetime.now(timezone.utc).date()
    stats_path = folder / "team_game_stats.csv"
    database = ROOT / "app" / "schedules.db"
    if not stats_path.is_file() and not database.is_file():
        raise HTTPException(404, "Schedule data is unavailable for this season.")
    completed = read_completed_games(stats_path, name, aliases, today) if stats_path.is_file() else []
    scheduled = read_scheduled_games(database, season, name, aliases) if database.is_file() else []
    games = make_schedule(completed, scheduled, aliases)

    if not include_projection:
        games = [game for game in games if game["result"] in ("W", "L")]

    rows, included_wins, expected_wins, included_games, omitted_finals = score_games(
        games, teams, members, efficiency, pace, today, {}
    )
    current_wab = included_wins - expected_wins
    projected_wab, projected_games, omitted_upcoming = None, 0, 0
    if include_projection:
        projected_wab, projected_games, omitted_upcoming = project_remaining(
            rows, teams[key], teams, efficiency, pace, bool(scheduled), current_wab, included_games
        )
    return {
        "team": name, "season": season, "games": rows,
        "benchmark": [{"team": display[k], "rank": ranks[k]} for k in members],
        "actual_wins": included_wins, "expected_wins": expected_wins,
        "wins_vs_cutline": current_wab if included_games else None,
        "projected_wab": projected_wab,
        "projected_games": projected_games, "omitted_upcoming": omitted_upcoming,
        "included_finals": included_games, "omitted_finals": omitted_finals,
        "has_schedule": bool(scheduled),
    }


@router.get("/wins_vs_cutline.html", include_in_schema=False)
def cutline_page():
    path = ROOT / "wins_vs_cutline.html"
    if not path.is_file():
        raise HTTPException(404, "Wins vs. Cutline page file is missing.")
    return FileResponse(path, media_type="text/html")


@router.get("/api/core/cutline/teams")
def cutline_teams(response: Response, season: int = Query(default=CURRENT_SEASON, ge=2000, le=2100)):
    try:
        _, _, display, _, _, _ = rated_teams(season)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Team ratings are unavailable for this season.") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "Team ratings could not be loaded.") from exc
    response.headers["Cache-Control"] = "no-store"
    return {"teams": sorted(display.values(), key=str.casefold)}


@router.get("/api/core/cutline")
def cutline(
    response: Response,
    team: str = Query(min_length=1, max_length=120),
    season: int = Query(default=CURRENT_SEASON, ge=2000, le=2100),
    include_projection: bool = True,
):
    try:
        result = calculate_cutline(team, season, include_projection)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Team ratings are unavailable for this season.") from exc
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise HTTPException(503, "Schedule or ratings data could not be loaded.") from exc
    response.headers["Cache-Control"] = "no-store"
    return result

def beat_bubble_probability(key, teams, members, efficiency, pace):
    opponents = [teams[member] for member in members if member != key]
    if not opponents:
        return None
    return sum(
        reference_probability(teams[key], opponent, efficiency, pace, "neutral")
        for opponent in opponents
    ) / len(opponents)


def season_leaderboard(season, today, include_projection=False):
    folder, aliases, display, teams, efficiency, pace = rated_teams(season)
    _, members = cutline_members(folder, aliases, teams)
    stats = folder / "team_game_stats.csv"
    database = ROOT / "app" / "schedules.db"
    completed = read_completed_games(stats, None, aliases, today) if stats.is_file() else {}
    scheduled = read_scheduled_games(database, season, None, aliases) if database.is_file() else {}
    probabilities = {}
    leaderboard = []
    projections = {}
    for key, name in display.items():
        games = make_schedule(completed.get(key, []), scheduled.get(key, []), aliases)
        finals = [game for game in games if game["result"] in ("W", "L")]
        rows, wins, expected, included, omitted = score_games(
            games if include_projection else finals, teams, members, efficiency, pace, today, probabilities
        )
        if include_projection:
            projected_wab, _, _ = project_remaining(
                rows, teams[key], teams, efficiency, pace, bool(scheduled.get(key)), wins - expected, included
            )
            bubble_probability = beat_bubble_probability(key, teams, members, efficiency, pace)
            projections[key] = {
                field: round(value, 10)
                for field, value in (("ev_wab", projected_wab), ("bb_pct", bubble_probability))
                if value is not None
            }
        if included:
            leaderboard.append((wins - expected, name, wins, expected, included, omitted, rows))
    leaderboard.sort(key=lambda row: (-row[0], row[1]))
    return members, leaderboard, projections


@lru_cache(maxsize=8)
def leaderboard_payload(season, today, source_versions):
    _, leaderboard, projections = season_leaderboard(season, today, include_projection=True)
    teams = {}
    previous = None
    for position, (wab, name, *_) in enumerate(leaderboard, 1):
        value = round(wab, 10)
        if value != previous:
            rank = position
        teams[team_key(name)] = {"wab": value, "rank": rank}
        previous = value
    for key, values in projections.items():
        if values:
            teams.setdefault(key, {}).update(values)
    return teams


def leaderboard_sources(season):
    folder = ROOT / "sportsdataverse_pbp" / "mbb" / str(season)
    sources = (
        folder / "team_season_stats.csv", folder / "team_game_stats.csv",
        ROOT / f"d1_teams_{season}.csv", ROOT / "app" / "schedules.db",
        ROOT / "app" / "schedules.db-wal", Path(__file__),
        ROOT / "project_matchups.py", ROOT / "team_schedule.py",
    )
    versions = []
    for path in sources:
        try:
            stat = path.stat()
        except FileNotFoundError:
            versions.append(None)
        else:
            versions.append((stat.st_mtime_ns, stat.st_size, stat.st_ino))
    return folder / "cutline_leaderboard_cache.json", tuple(versions)


def get_leaderboard(season, today, *, warm=False):
    path, versions = leaderboard_sources(season)
    stamp = json.dumps([season, today.isoformat(), versions], separators=(",", ":"))
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(snapshot, dict) and snapshot.get("stamp") == stamp:
            teams = snapshot.get("teams")
            if isinstance(teams, dict):
                return teams
    except (OSError, ValueError):
        pass

    teams = leaderboard_payload(season, today, versions)
    if warm:
        _, current_versions = leaderboard_sources(season)
        if current_versions != versions:
            raise ValueError("Leaderboard inputs changed during the build. Run the warm-up again.")
        with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
        try:
            temporary.write_text(json.dumps({"stamp": stamp, "teams": teams}), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return teams


def leaderboard_aliases(season, teams):
    aliases = {key: teams.get(team_key(name)) for key, name in aliases_for(season).items()}
    return {**{key: value for key, value in aliases.items() if value is not None}, **teams}


def core_rankings_path(season):
    return ROOT / "sportsdataverse_pbp" / "mbb" / str(season) / "core_rankings.json"


def build_core_rankings(season, today):
    path = core_rankings_path(season)
    _, versions = leaderboard_sources(season)
    stamp = hashlib.sha256(json.dumps([season, today.isoformat(), versions]).encode()).hexdigest()
    try:
        if json.loads(path.read_text(encoding="utf-8")).get("stamp") == stamp:
            return False
    except (OSError, ValueError, AttributeError):
        pass

    required = {
        "team", "competitive_adj_net_eff", "competitive_adj_oe", "competitive_adj_de",
        "competitive_sos_net", "competitive_off_sos", "competitive_def_sos",
    }
    visible = required | {"conference", "record", "wins", "losses"}
    with (path.parent / "team_season_stats.csv").open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        headers = [name for name in reader.fieldnames or [] if name.strip().lower() in visible]
        if not required.issubset(name.strip() for name in headers):
            raise ValueError("Core rankings CSV is missing required columns.")
        rows = [headers, *([row.get(name) or "" for name in headers] for row in reader)]
    if len(rows) < 2:
        raise ValueError("Core rankings CSV has no teams.")

    tiers = tier_records(Response(), season)
    ratings = get_leaderboard(season, today)
    if not tiers["records"] or not any("wab" in team for team in ratings.values()):
        raise ValueError("D-I records or WAB are unavailable for the Core rankings snapshot.")
    snapshot = {
        "stamp": stamp,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "season": season,
        "rows": rows,
        "tiers": tiers,
        "wab": leaderboard_aliases(season, ratings),
    }
    if leaderboard_sources(season)[1] != versions:
        raise ValueError("Core rankings inputs changed during the build. Run the refresh again.")
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(snapshot, handle, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return True


@router.get("/api/core/rankings", response_class=FileResponse)
def core_rankings(season: int = Query(default=CURRENT_SEASON, ge=2000, le=2100)):
    path = core_rankings_path(season)
    if not path.is_file():
        raise HTTPException(404, "Core rankings snapshot has not been published.")
    return FileResponse(path, media_type="application/json", headers={"Cache-Control": "public, max-age=60"})


@router.get("/api/core/cutline/leaderboard")
def cutline_leaderboard(response: Response, season: int = Query(default=CURRENT_SEASON, ge=2000, le=2100)):
    try:
        teams = get_leaderboard(season, datetime.now(timezone.utc).date())
        teams = leaderboard_aliases(season, teams)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Team ratings are unavailable for this season.") from exc
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise HTTPException(503, "Wins vs. Cutline could not be calculated.") from exc
    response.headers["Cache-Control"] = "no-store"
    return {"teams": teams}


def main():
    parser = argparse.ArgumentParser(description="Print the top ten teams by Agrest Wins vs. Cutline.")
    parser.add_argument("--season", type=int, default=CURRENT_SEASON)
    parser.add_argument("--warm-leaderboard", action="store_true", help="Precompute the Core WAB, EV WAB, and BB% leaderboard cache.")
    parser.add_argument("--build-core-rankings", action="store_true",
                        help="Build the combined Core rankings snapshot.")
    args = parser.parse_args()
    today = datetime.now(timezone.utc).date()
    try:
        if args.build_core_rankings:
            updated = build_core_rankings(args.season, today)
            print("Core rankings snapshot updated." if updated else "Core rankings snapshot is up to date.")
            return
        if args.warm_leaderboard:
            teams = get_leaderboard(args.season, today, warm=True)
            print(f"Cutline leaderboard cache ready for {len(teams):,} teams.")
            return
        members, leaderboard, _ = season_leaderboard(args.season, today)
    except (OSError, ValueError, sqlite3.Error, HTTPException) as exc:
        parser.exit(1, f"{getattr(exc, 'detail', str(exc))}\n")
    if not leaderboard:
        parser.exit(1, "No completed games with usable opponent ratings and venues.\n")

    print(f"Agrest Wins vs. Cutline | {args.season} | {len(members)} benchmark teams, ranks 45–60")
    print(f"{'Rank':>4}  {'Team':<27} {'WAB':>7} {'Wins':>5} {'Exp.':>7} {'Games':>5} {'Excluded':>8}")
    top = leaderboard[:10]
    for rank, (wab, name, wins, expected, included, omitted, _) in enumerate(top, 1):
        print(f"{rank:>4}  {name:<27} {wab:>+7.2f} {wins:>5} {expected:>7.2f} {included:>5} {omitted:>8}")


    _, leader, _, _, _, _, games = top[0]
    print(f"\n{leader} | Completed-game breakdown")
    print(f"{'Date':<10} {'Site':<7} {'Opponent':<27} {'Result':<11} {'Cutline win %':>13} {'WAB':>7}")
    for game in games:
        site = {"H": "Home", "A": "Away", "N": "Neutral"}.get(game["site"], "—")
        result = " ".join(str(part) for part in (game["result"], game["score"]) if part)
        prefix = f"{game['date']:<10} {site:<7} {game['opponent']:<27} {result:<11}"
        if "unavailable" in game:
            print(f"{prefix} {'—':>13} {'—':>7}  ({game['unavailable']})")
        else:
            print(f"{prefix} {game['probability']:>13.1%} {game['contribution']:>+7.2f}")


if __name__ == "__main__":
    main()
