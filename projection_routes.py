"""Serve the matchup projection page and its ratings-backed API."""

import random
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import FileResponse

from project_matchups import (
    SIMULATIONS_PER_MATCHUP,
    find_team,
    load_ratings,
    project_score,
    simulate_final,
    summarize_matchup,
)

router = APIRouter()
ROOT = Path(__file__).resolve().parent


def season_ratings(season):
    path = ROOT / "sportsdataverse_pbp" / "mbb" / str(season) / "team_season_stats.csv"
    try:
        return load_ratings(path)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Team ratings are unavailable for this season.") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "Team ratings could not be loaded.") from exc


@router.get("/projection.html", include_in_schema=False)
def projection_page():
    path = ROOT / "projection.html"
    if not path.is_file():
        raise HTTPException(404, "Projection page file is missing.")
    return FileResponse(path, media_type="text/html")


@router.get("/api/core/projection/teams")
def projection_teams(response: Response, season: int = Query(default=2027, ge=2000, le=2100)):
    ratings, _, _ = season_ratings(season)
    response.headers["Cache-Control"] = "no-store"
    return {"teams": sorted((rating.name for rating in ratings.values()), key=str.casefold)}


@router.get("/api/core/projection")
def matchup_projection(
    response: Response,
    team_a: str = Query(min_length=1, max_length=120),
    team_b: str = Query(min_length=1, max_length=120),
    site: Literal["home", "away", "neutral"] = "neutral",
    mode: Literal["average", "random"] = "average",
    season: int = Query(default=2027, ge=2000, le=2100),
):
    ratings, efficiency, pace = season_ratings(season)
    try:
        first, second = find_team(team_a, ratings), find_team(team_b, ratings)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if first == second:
        raise HTTPException(422, "Choose two different teams.")

    # Use the same seeded simulation pool for both modes and either input order.
    if first.name > second.name:
        first, second = second, first
        site = {"home": "away", "away": "home", "neutral": "neutral"}[site]
    rng = random.Random(f"{first.name}|{second.name}|{site}")

    if mode == "average":
        first_wins, high, low, _ = summarize_matchup(first, second, efficiency, pace, site, rng)
    else:
        expected_a, expected_b, possessions = project_score(first, second, efficiency, pace, site)
        draw = random.SystemRandom().randrange(1, SIMULATIONS_PER_MATCHUP + 1)
        for _ in range(draw):
            score_a, score_b, _ = simulate_final(expected_a, expected_b, possessions, rng)
        first_wins = score_a > score_b
        high, low = max(score_a, score_b), min(score_a, score_b)

    winner, opponent = (first, second) if first_wins else (second, first)
    response.headers["Cache-Control"] = "no-store"
    return {"winner": winner.name, "winner_score": high, "opponent": opponent.name, "opponent_score": low}
