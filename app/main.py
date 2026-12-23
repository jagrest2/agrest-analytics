import os
from fastapi import FastAPI, Request, Query
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
import pandas as pd
import random
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import json
from fastapi import HTTPException
import sqlite3
from itertools import combinations
from pathlib import Path
from fastapi import APIRouter, HTTPException


# Note: Make sure your "model.py" file is renamed to "simulation.py" 
# so this import works correctly!
try:
    from .py import simulation
except ImportError:
    import app.py.simulation as simulation

try:
    from . import bracketology_api
except ImportError:
    import app.bracketology.bracketology_api as bracketology_api

try:
    from . import bracketology_admin_api
except ImportError:
    import app.bracketology.bracketology_admin_api as bracketology_admin_api

app = FastAPI()
app.include_router(bracketology_api.router)
app.include_router(bracketology_admin_api.router)


router = APIRouter(prefix="/api/bracketology/admin", tags=["admin"])

# Resolves to: app/bracketology/bracketology.db
DB_PATH = Path(__file__).parent / "bracketology.db"

@router.post("/editions/{edition_id}/publish")
def publish_edition(edition_id: str):
    if not DB_PATH.exists():
        raise HTTPException(status_code=500, detail=f"Database not found at {DB_PATH}")
        
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # Check if the edition exists
    cursor.execute("SELECT edition_id FROM editions WHERE edition_id = ?", (edition_id,))
    if not cursor.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="Edition not found")
    
    # Update status to 'published' without validating team completion
    cursor.execute("UPDATE editions SET status = 'published' WHERE edition_id = ?", (edition_id,))
    conn.commit()
    conn.close()
    
    return {"message": f"Edition {edition_id} published successfully"}

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], 
    allow_methods=["*"],
    allow_headers=["*"],
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
static_path = os.path.join(BASE_DIR, "static")

app.mount("/static", StaticFiles(directory=static_path), name="static")

@app.get("/teams")
def get_teams():
    # FIX: Point to the exact directory where the CSV lives
    df = pd.read_csv("app/data/2026/output3.csv")
    
    # Clean up the data: drop empty rows and ensure everything is a string
    df = df.dropna(subset=['Team'])
    df['Team'] = df['Team'].astype(str)
    
    # Get unique team names and sort them alphabetically
    teams = sorted(df['Team'].unique().tolist())
    return {"teams": teams}

# CHANGED: Endpoint matches HTML fetch, and home_court defaults to False
@app.get("/simulate")
def simulate(home: str, away: str, home_court: bool = False):
    score_h, score_a = simulation.predict_score_simulated(home, away, home_court)
    if score_h == score_a:
        if random.choice([0, 1]) == 0:
            score_h += 1
        else:
            score_a += 1
    winner = home if score_h > score_a else away
    margin = abs(score_h - score_a)
    
    # Track the matchup in SQLite
    db_stats = simulation.update_count(home, away, winner, margin)
    
    t_list = sorted([home, away])
    home_series_wins = db_stats[1] if home == t_list[0] else db_stats[2]
    away_series_wins = db_stats[2] if home == t_list[0] else db_stats[1]

    return {
        "home_score": score_h,
        "away_score": score_a,
        "series_record": f"{home}: {home_series_wins} wins | {away}: {away_series_wins} wins",
        "total_sims": db_stats[0]
    }

@app.get("/batch")
def batch(home: str, away: str, home_court: bool = False, games: int = 100):
    print(f"--- SERVER RECEIVED GAMES: {games} ---") # <-- Add this
    results = simulation.batch(home, away, home_court, iterations=games)
    return results

@app.get("/")
def read_root():
    return {"status": "Online", "message": "Visit /static/index.html to use the app"}

# Calculate the exact, absolute path to your 'static' folder on your hard drive
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(CURRENT_DIR, "static")
TABLE_HTML_PATH = os.path.join(STATIC_DIR, "table.html")
TEAM_HTML_PATH = os.path.join(STATIC_DIR, "team.html")

# 1. Your Data API Endpoint (The frontend JavaScript calls this)
@app.get("/api/efficiencies")
async def get_efficiencies():
    try:
        # Load your team statistics
        df = pd.read_csv("app/data/2026/output3.csv")
        df = df.fillna(0)
        df = df[df["Possessions"] != 0]

        # Read your newly pre-built schedules lookup map
        json_path = "app/data/2026/schedules.json"
        if os.path.exists(json_path):
            with open(json_path, "r", encoding="utf-8") as f:
                schedules_data = json.load(f)
            
            # Map the clean opponent arrays straight into each row record
            df['Opponents'] = df['Team'].map(lambda team_name: schedules_data.get(team_name.strip(), []))
        else:
            df['Opponents'] = [[] for _ in range(len(df))]

        return df.to_dict(orient="records")
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# 2. ROUTE FALLBACK A: If you type http://127.0.0.1:8000/table
@app.get("/table")
async def serve_table_no_ext():
    if os.path.exists(TABLE_HTML_PATH):
        return FileResponse(TABLE_HTML_PATH)
    return {"error": f"Could not find table.html at verified path: {TABLE_HTML_PATH}"}

# 3. ROUTE FALLBACK B: If you type http://127.0.0.1:8000/table.html
@app.get("/table.html")
async def serve_table_with_ext():
    if os.path.exists(TABLE_HTML_PATH):
        return FileResponse(TABLE_HTML_PATH)
    return {"error": f"Could not find table.html at verified path: {TABLE_HTML_PATH}"}


@app.get("/api/team-profile")
async def get_team_profile(name: str, season: int = 2027):
    conn = None

    try:
        base_dir = Path(__file__).resolve().parent
        db_path = base_dir / "ratings.db"

        if not db_path.exists():
            raise HTTPException(
                status_code=500,
                detail=f"Ratings database not found: {db_path}",
            )

        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute(
            """
            SELECT *
            FROM efficiency_ratings
            WHERE team = ?
              AND (season = ? OR season = ?)
            LIMIT 1
            """,
            (name, str(season), season),
        )

        row = cursor.fetchone()

        if row is None:
            raise HTTPException(
                status_code=404,
                detail=f"No ratings found for {name} in season {season}.",
            )

        return dict(row)

    except HTTPException:
        raise

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to load team ratings: {str(e)}",
        )

    finally:
        if conn is not None:
            conn.close()

    
    

@app.get("/api/player-stats")
async def get_player_stats(
    season: int = 2027,
    team: str | None = None,
):
    base_dir = Path(__file__).resolve().parent
    file_path = (
        base_dir / "data" / "player_season" / f"players_{season}.json"
    )

    if not file_path.exists():
        raise HTTPException(
            status_code=404,
            detail=(
                f"No player data saved for season {season}. "
                "Run scrape_player_season.py first."
            ),
        )

    try:
        with open(file_path, "r", encoding="utf-8") as f:
            players = json.load(f)

        if team:
            # Exact, case-insensitive team matching.
            # This prevents Michigan State from matching Michigan.
            requested_team = team.strip().casefold()
            players = [
                player for player in players
                if str(player.get("team", "")).strip().casefold()
                == requested_team
            ]

        return {
            "season": season,
            "team": team,
            "count": len(players),
            "players": players,
        }

    except json.JSONDecodeError:
        raise HTTPException(
            status_code=500,
            detail=f"Player data file for {season} is invalid JSON.",
        )


@app.get("/api/team-schedule")
async def get_team_schedule(team: str, season: int = 2027):
    """Retrieve a team's schedule and cumulative records."""

    db_path = Path(__file__).resolve().parent / "schedules.db"

    if not db_path.exists():
        raise HTTPException(
            status_code=500,
            detail=f"Schedule database not found: {db_path}"
        )

    conn = None

    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute(
            """
            SELECT
                game_id,
                date,
                team,
                opponent,
                result,
                team_score,
                opponent_score,
                team_record,
                location,
                completed,
                tournament,
                gametype,
                notes
            FROM team_schedules
            WHERE season = ?
              AND team = ? COLLATE NOCASE
            ORDER BY date ASC, game_id ASC
            """,
            (season, team.strip())
        )

        rows = cursor.fetchall()

        return {
            "team": team,
            "season": season,
            "count": len(rows),
            "games": [dict(row) for row in rows]
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to load team schedule: {str(e)}"
        )

    finally:
        if conn is not None:
            conn.close()


# --- ROUTE FALLBACK A: /team ---
@app.get("/team")
async def serve_team_no_ext():
    if os.path.exists(TEAM_HTML_PATH):
        return FileResponse(TEAM_HTML_PATH)
    return {"error": f"Could not find team.html at verified path: {TEAM_HTML_PATH}"}

# --- ROUTE FALLBACK B: /team.html ---
@app.get("/team.html")
async def serve_team_with_ext():
    if os.path.exists(TEAM_HTML_PATH):
        return FileResponse(TEAM_HTML_PATH)
    return {"error": f"Could not find team.html at verified path: {TEAM_HTML_PATH}"}

@app.get("/api/conferences")
def get_conferences():
    file_path = "app/data/2027/conferences.json"

    try:
        with open(file_path, "r") as f:
            return json.load(f)
    except FileNotFoundError:
        raise HTTPException(
            status_code=404, 
            detail="The conference analysis database file was not found on the server."
        )
    
@app.get("/api/team-analytics")
def get_team_analytics(name: str):
    """Fetches full roster efficiencies and the best lineup combinations for a specific team."""
    db_path = "agrest_analytics.db"
    if not os.path.exists(db_path):
        raise HTTPException(status_code=500, detail="Database not found.")
        
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    # 1. Lookup Team ID based on the display name
    cursor.execute("""
        SELECT team_id
        FROM teams
        WHERE display_name = ?
        OR display_name LIKE ? || ' %'
        COLLATE NOCASE
        """, (name, name))
    team_row = cursor.fetchone()
    if not team_row:
        conn.close()
        raise HTTPException(status_code=404, detail="Team not found in master database.")
    team_id = team_row["team_id"]

    # 2. Get the Master Roster for this team to map IDs to Names
    cursor.execute("SELECT player_id, full_name, jersey, position FROM players WHERE team_id = ?", (team_id,))
    players_dict = {str(row["player_id"]): dict(row) for row in cursor.fetchall()}

    # 3. Load all stints for this team
    cursor.execute("""
        SELECT p1, p2, p3, p4, p5, possessions, points_for, points_against, seconds_played 
        FROM lineup_stints WHERE team_id = ?
    """, (team_id,))
    stints = [dict(row) for row in cursor.fetchall()]
    conn.close()

    # 4. In-Memory Combinatorics Engine
    combo_stats = {}
    
    for stint in stints:
        # Extract active players, ignoring empty slots or UNKNOWN errors
        lineup = [str(stint[f"p{i}"]) for i in range(1, 6) if stint[f"p{i}"] and stint[f"p{i}"] != "UNKNOWN"]
        poss = stint["possessions"]
        
        if poss == 0 and stint["seconds_played"] == 0:
            continue
            
        # Explode this stint into 1-man, 2-man, 3-man, 4-man, and 5-man sub-combinations
        for r in range(1, len(lineup) + 1):
            for combo in combinations(lineup, r):
                combo_key = tuple(sorted(combo))
                if combo_key not in combo_stats:
                    combo_stats[combo_key] = {"poss": 0.0, "pf": 0, "pa": 0, "secs": 0}
                
                combo_stats[combo_key]["poss"] += poss
                combo_stats[combo_key]["pf"] += stint["points_for"]
                combo_stats[combo_key]["pa"] += stint["points_against"]
                combo_stats[combo_key]["secs"] += stint["seconds_played"]

    # 5. Format the data for the Frontend
    roster_stats = []
    best_lineups = {2: [], 3: [], 4: [], 5: []}

    for combo_key, stats in combo_stats.items():
        poss = stats["poss"]
        if poss == 0:
            continue

        off_eff = (stats["pf"] / poss) * 100.0
        def_eff = (stats["pa"] / poss) * 100.0
        net_eff = off_eff - def_eff
        
        names = [players_dict.get(pid, {}).get("full_name", f"Unknown ({pid})") for pid in combo_key]
        
        record = {
            "ids": list(combo_key),
            "names": names,
            "possessions": round(poss, 1),
            "minutes": round(stats["secs"] / 60.0, 1),
            "off_eff": round(off_eff, 2),
            "def_eff": round(def_eff, 2),
            "net_eff": round(net_eff, 2)
        }

        size = len(combo_key)
        if size == 1:
            pid = combo_key[0]
            record["jersey"] = players_dict.get(pid, {}).get("jersey", "-")
            record["position"] = players_dict.get(pid, {}).get("position", "-")
            # Only include players who actually played
            if record["minutes"] > 0:
                roster_stats.append(record)
        elif size in best_lineups and poss >= 20: # Must have at least 20 possessions together!
            best_lineups[size].append(record)

    # Sort Roster by Minutes Played
    roster_stats.sort(key=lambda x: x["minutes"], reverse=True)
    
    # Sort Lineups by Net Efficiency and keep the Top 10
    for size in best_lineups:
        best_lineups[size].sort(key=lambda x: x["net_eff"], reverse=True)
        best_lineups[size] = best_lineups[size][:10]

    return {
        "team_id": team_id,
        "team_name": name,
        "roster": roster_stats,
        "best_lineups": best_lineups
    }

@app.get("/api/custom-lineup")
def calculate_custom_lineup(team_id: int, pids: str):
    """Calculates efficiency for a specific user-selected combination of players."""
    conn = sqlite3.connect("agrest_analytics.db")
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    # The user sends comma-separated player IDs (e.g., "4431678,4500123")
    selected_set = set(pids.split(","))

    cursor.execute("""
        SELECT p1, p2, p3, p4, p5, possessions, points_for, points_against, seconds_played 
        FROM lineup_stints WHERE team_id = ?
    """, (team_id,))
    
    total_poss = 0.0
    total_pf = 0
    total_pa = 0
    total_secs = 0

    for row in cursor.fetchall():
        lineup = {str(row["p1"]), str(row["p2"]), str(row["p3"]), str(row["p4"]), str(row["p5"])}
        
        # Core Logic: If the selected players are a subset of the 5 guys on the floor, count the stats!
        if selected_set.issubset(lineup):
            total_poss += row["possessions"]
            total_pf += row["points_for"]
            total_pa += row["points_against"]
            total_secs += row["seconds_played"]
            
    conn.close()

    if total_poss == 0:
        return {"error": "This combination has not logged a single possession together."}

    off_eff = (total_pf / total_poss) * 100.0
    def_eff = (total_pa / total_poss) * 100.0
    net_eff = off_eff - def_eff

    return {
        "possessions": round(total_poss, 1),
        "minutes": round(total_secs / 60.0, 1),
        "off_eff": round(off_eff, 2),
        "def_eff": round(def_eff, 2),
        "net_eff": round(net_eff, 2)
    }


# Enable CORS so your frontend can communicate with FastAPI
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/ratings/{season}")
async def get_ratings(season: int):
    try:
        conn = sqlite3.connect("app/ratings.db")
        cursor = conn.cursor()

        # Check against both string and int representation to catch SQLite type mismatches
        cursor.execute(
            "SELECT * FROM efficiency_ratings WHERE season = ? OR season = ?", 
            (str(season), season)
        )
        
        # Check if query returned columns/rows
        if not cursor.description:
            conn.close()
            return []

        columns = [description[0] for description in cursor.description]
        rows = cursor.fetchall()
        conn.close()

        if not rows:
            return []

        # Convert SQLite rows to a list of dicts
        data = [dict(zip(columns, row)) for row in rows]
        return data

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/bracketology/{season}")
async def get_bracketology(season: int):
    """Generate a 76-team bracketology field from Agrest Analytics ratings."""

    db_path = Path(__file__).resolve().parent / "ratings.db"

    if not db_path.exists():
        raise HTTPException(
            status_code=500,
            detail=f"Ratings database not found: {db_path}"
        )

    conn = None

    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row

        rows = conn.execute(
            """
            SELECT team, conference, net_eff
            FROM efficiency_ratings
            WHERE CAST(season AS INTEGER) = ?
            """,
            (season,)
        ).fetchall()

        if not rows:
            raise HTTPException(
                status_code=404,
                detail=f"No ratings found for season {season}."
            )

        teams = [dict(row) for row in rows]

        # Clean the data and ensure ratings are numeric.
        valid_teams = []

        for team in teams:
            name = str(team.get("team") or "").strip()
            conference = str(team.get("conference") or "").strip()

            try:
                net_eff = float(team["net_eff"])
            except (TypeError, ValueError):
                continue

            if name and conference and pd.notna(net_eff):
                valid_teams.append({
                    "team": name,
                    "conference": conference,
                    "net_eff": net_eff
                })

        # Remove duplicate team records, keeping the highest rating.
        unique_teams = {}

        for team in valid_teams:
            key = team["team"].casefold()

            if (
                key not in unique_teams
                or team["net_eff"] > unique_teams[key]["net_eff"]
            ):
                unique_teams[key] = team

        teams = list(unique_teams.values())

        # Rank all teams by net efficiency, highest first.
        teams.sort(key=lambda x: (-x["net_eff"], x["team"].casefold()))

        for rank, team in enumerate(teams, start=1):
            team["overall_rank"] = rank

        # Select the highest-rated team from each conference.
        conference_champions = {}

        for team in teams:
            conference_key = team["conference"].casefold()

            if conference_key not in conference_champions:
                conference_champions[conference_key] = team

        automatic_bids = list(conference_champions.values())

        automatic_names = {
            team["team"].casefold()
            for team in automatic_bids
        }

        # Remove automatic qualifiers from the at-large pool.
        at_large_candidates = [
            team for team in teams
            if team["team"].casefold() not in automatic_names
        ]

        # Select the 44 highest-rated remaining teams.
        at_large_bids = at_large_candidates[:44]

        # Separate direct-entry teams from preliminary-round teams.
        automatic_bids.sort(
            key=lambda x: x["net_eff"],
            reverse=True
        )
        at_large_bids.sort(
            key=lambda x: x["net_eff"],
            reverse=True
        )

        automatic_direct = automatic_bids[:20]
        automatic_play_in = automatic_bids[20:]

        at_large_direct = at_large_bids[:32]
        at_large_play_in = at_large_bids[32:]

        # Create preliminary-round matchups.
        def create_matchups(teams, game_type, seed):
            ordered = sorted(
                teams,
                key=lambda x: x["net_eff"]
            )

            games = []

            for i in range(len(ordered) // 2):
                lower = ordered[i]
                higher = ordered[-(i + 1)]

                games.append({
                    "game_id": (
                        f"{game_type}_{seed}_{i + 1}"
                        if seed is not None
                        else f"{game_type}_{i + 1}"
                    ),
                    "seed": seed,
                    "team1": higher,
                    "team2": lower,
                    "placeholder": "PLAY IN WINNER",
                    "average_net_eff": round(
                        (higher["net_eff"] + lower["net_eff"]) / 2,
                        2
                    )
                })

            return games

        # Automatic play-ins:
        # Bottom 8 compete for four 16-seed positions.
        # Next-lowest 4 compete for two 15-seed positions.
        automatic_play_in_games = []

        automatic_play_in_games.extend(
            create_matchups(
                automatic_play_in[4:],
                "automatic",
                16
            )
        )

        automatic_play_in_games.extend(
            create_matchups(
                automatic_play_in[:4],
                "automatic",
                15
            )
        )

        # At-large play-ins: six games.
        at_large_play_in_games = create_matchups(
            at_large_play_in,
            "at_large",
            None
        )

        # Build the 52 direct-entry teams.
        direct_teams = automatic_direct + at_large_direct

        automatic_direct_names = {
            team["team"].casefold()
            for team in automatic_direct
        }

        # Build a unified ranking of 52 direct teams and
        # six at-large play-in matchup averages.
        seeded_entries = []

        for team in direct_teams:
            seeded_entries.append({
                **team,
                "slot_type": "Team",
                "bid_type": (
                    "Automatic"
                    if team["team"].casefold() in automatic_direct_names
                    else "At-large"
                ),
                "game_id": None
            })

        for game in at_large_play_in_games:
            seeded_entries.append({
                "team": "PLAY IN WINNER",
                "conference": "",
                "net_eff": game["average_net_eff"],
                "overall_rank": None,
                "slot_type": "Play-in Winner",
                "bid_type": "At-large Play-in",
                "game_id": game["game_id"]
            })

        # Rank the 58 entries together.
        seeded_entries.sort(
            key=lambda x: (
                -x["net_eff"],
                x["team"].casefold()
            )
        )

        main_field = []

        # Fill seeds 1-14 with the first 56 entries.
        # The final two direct entries receive seed 15.
        for index, entry in enumerate(seeded_entries):
            if index < 56:
                seed = (index // 4) + 1
                seed_order = (index % 4) + 1
            else:
                seed = 15
                seed_order = (index - 56) + 1

            main_field.append({
                **entry,
                "seed": seed,
                "seed_order": seed_order
            })

            # Store the assigned seed on the corresponding game.
            if entry["slot_type"] == "Play-in Winner":
                for game in at_large_play_in_games:
                    if game["game_id"] == entry["game_id"]:
                        game["seed"] = seed
                        game["seed_order"] = seed_order
                        break

        # Add the six automatic play-in placeholders.
        for index, game in enumerate(automatic_play_in_games):
            seed = game["seed"]

            if seed == 15:
                seed_order = index - 1
            else:
                seed_order = index + 1

            main_field.append({
                "team": "PLAY IN WINNER",
                "conference": None,
                "net_eff": None,
                "seed": seed,
                "seed_order": seed_order,
                "game_id": game["game_id"],
                "game_type": "automatic"
            })

        # Sort all 64 bracket positions.
        main_field.sort(
            key=lambda x: (x["seed"], x["seed_order"])
        )

        # Identify the next eight teams outside the 76-team field.
        selected_names = {
            team["team"].casefold()
            for team in automatic_bids + at_large_bids
        }

        remaining_teams = [
            team for team in teams
            if team["team"].casefold() not in selected_names
        ]

        first_four_out = remaining_teams[:4]
        next_four_out = remaining_teams[4:8]

        return {
            "season": season,
            "rating_metric": "net_eff",
            "conference_count": len(conference_champions),
            "automatic_bid_count": len(automatic_bids),
            "at_large_bid_count": len(at_large_bids),
            "field_count": len(automatic_bids) + len(at_large_bids),
            "main_field_count": len(main_field),
            "main_field": main_field,
            "automatic_play_in_games": automatic_play_in_games,
            "at_large_play_in_games": at_large_play_in_games,
            "first_four_out": first_four_out,
            "next_four_out": next_four_out
        }

    except HTTPException:
        raise

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to generate bracketology: {str(e)}"
        )

    finally:
        if conn is not None:
            conn.close()


@app.get("/team/{team_name}")
async def team_page(team_name: str, season: int = 2026):
    if not os.path.exists(TEAM_HTML_PATH):
        raise HTTPException(
            status_code=404,
            detail=f"team.html not found at {TEAM_HTML_PATH}",
        )

    return FileResponse(TEAM_HTML_PATH)


@app.get("/api/rapm/{season}")
def get_rapm_ratings(season: int = 2026):
    conn = sqlite3.connect("cbb_pbp_analytics.db")
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    rows = cursor.execute("""
        SELECT player_name, offense_rapm, defense_rapm, total_rapm 
        FROM rapm_ratings 
        WHERE season = ? 
        ORDER BY total_rapm DESC
    """, (season,)).fetchall()
    
    conn.close()
    return [dict(row) for row in rows]



# ALWAYS AT BOTTOM
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
