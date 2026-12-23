import sqlite3
import requests
import pandas as pd
import numpy as np
from sklearn.linear_model import Ridge
import logging
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# 1. Create the session object
session = requests.Session()

# 2. Configure automatic retry behavior
retries = Retry(
    total=3,
    backoff_factor=2,  # Waits 2s, 4s, 8s between retries
    status_forcelist=[500, 502, 503, 504],
    raise_on_status=False
)

# 3. Attach the retry adapter to HTTPS requests
session.mount('https://', HTTPAdapter(max_retries=retries))

# Configuration
API_KEY = "m4o2IJsSYjMPtoyMxxCgSevpztowGUdZX7ByF0nypyk4Up5SW8WLYhbCKtLvF22e"  # Replace with your actual cbbdata / CollegeBasketballData API key
DB_NAME = "cbb_pbp_analytics.db"

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

# ==========================================
# 1. DATABASE SETUP
# ==========================================
def init_db():
    """Initializes SQLite database tables for storing raw plays, stints, and RAPM outputs."""
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    
    # Table to store unique possession stints
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS lineup_stints (
        stint_id INTEGER PRIMARY KEY AUTOINCREMENT,
        GameId TEXT,
        offense_team TEXT,
        defense_team TEXT,
        offense_lineup TEXT, -- Comma-separated list of 5 players
        defense_lineup TEXT, -- Comma-separated list of 5 players
        points_scored INTEGER,
        possessions REAL
    );
    """)
    
    # Table to store calculated RAPM leaderboards
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS rapm_ratings (
        season INTEGER,
        player_name TEXT,
        offense_rapm REAL,
        defense_rapm REAL,
        total_rapm REAL,
        PRIMARY KEY (season, player_name)
    );
    """)
    
    conn.commit()
    conn.close()
    logging.info("Database initialized successfully.")

# ==========================================
# 2. INGESTION & LINEUP TRACKING PIPELINE
# ==========================================
def fetch_and_store_date(date_str):
    url = f"https://api.collegebasketballdata.com/plays/date?date={date_str}"
    headers = {"Authorization": f"Bearer {API_KEY}"}
    
    logging.info(f"Fetching play-by-play data for {date_str}...")
    try:
        resp = session.get(url, headers=headers, timeout=(10, 60))
    except Exception as e:
        logging.error(f"Network error fetching {date_str}: {e}")
        return

    if resp.status_code != 200:
        logging.error(f"Failed to fetch data for {date_str}: {resp.status_code} - {resp.text}")
        return
        
    plays = resp.json()
    if not isinstance(plays, list) or len(plays) == 0:
        logging.warning(f"No plays found for date {date_str}.")
        return

    # Print structural diagnostic for the first play with onFloor data
    for sample_play in plays:
        on_floor_sample = sample_play.get('onFloor') or sample_play.get('OnFloor') or []
        if len(on_floor_sample) > 0:
            logging.info(f"Sample play keys: {list(sample_play.keys())}")
            logging.info(f"Sample onFloor item: {on_floor_sample[0]}")
            break

    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    stints_added = 0
    plays_with_10_players = 0

    for play in plays:
        game_id = play.get('GameId') or play.get('gameId')
        team = play.get('Team') or play.get('team')
        opponent = play.get('Opponent') or play.get('opponent')
        
        # Determine home and away teams safely
        is_home = play.get('IsHomeTeam') if play.get('IsHomeTeam') is not None else play.get('isHomeTeam')
        if is_home:
            home_team, away_team = team, opponent
        else:
            home_team, away_team = opponent, team

        on_floor_list = play.get('onFloor') or play.get('OnFloor') or []
        
        if len(on_floor_list) == 10:
            plays_with_10_players += 1

        home_players = []
        away_players = []

        for player in on_floor_list:
            # Check all possible case variations for player fields
            p_name = player.get('Name') or player.get('name') or player.get('athleteName')
            p_team = player.get('Team') or player.get('team') or player.get('teamName')
            
            if p_name and p_team:
                if str(p_team).strip().lower() == str(home_team).strip().lower():
                    home_players.append(str(p_name))
                elif str(p_team).strip().lower() == str(away_team).strip().lower():
                    away_players.append(str(p_name))

        # Check for valid lineups
        if len(home_players) == 5 and len(away_players) == 5:
            pts = play.get('ScoreValue', 0) or play.get('scoreValue', 0) or 0
            poss_team = team if team else home_team

            if str(poss_team).strip().lower() == str(home_team).strip().lower():
                off_lineup = ",".join(sorted(home_players))
                def_lineup = ",".join(sorted(away_players))
                off_team, def_team = home_team, away_team
            else:
                off_lineup = ",".join(sorted(away_players))
                def_lineup = ",".join(sorted(home_players))
                off_team, def_team = away_team, home_team

            cursor.execute("""
            INSERT INTO lineup_stints (game_id, offense_team, defense_team, offense_lineup, defense_lineup, points_scored, possessions)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (str(game_id), off_team, def_team, off_lineup, def_lineup, pts, 1.0))
            stints_added += 1

    conn.commit()
    conn.close()
    logging.info(f"Total plays with 10 players on floor: {plays_with_10_players}")
    logging.info(f"Successfully processed {stints_added} possession stints for {date_str}.")

# ==========================================
# 3. REGULARIZED ADJUSTED PLUS-MINUS (RAPM)
# ==========================================
def calculate_and_save_rapm(season=2026, alpha=50.0):
    """Reads all stored possession stints from SQLite and fits Ridge Regression."""
    conn = sqlite3.connect(DB_NAME)
    stints_df = pd.read_sql_query("SELECT * FROM lineup_stints", conn)
    
    if len(stints_df) < 50:
        logging.warning(f"Not enough possession stints ({len(stints_df)}) in DB to run RAPM. Fetch more dates first.")
        conn.close()
        return

    logging.info(f"Running RAPM calculation over {len(stints_df)} possession stints...")

    # Parse player list
    all_players = set()
    for _, row in stints_df.iterrows():
        all_players.update(row['offense_lineup'].split(','))
        all_players.update(row['defense_lineup'].split(','))

    sorted_players = sorted([p for p in all_players if p])
    player_to_idx = {player: idx for idx, player in enumerate(sorted_players)}
    n_players = len(sorted_players)
    n_stints = len(stints_df)

    # Construct sparse design matrices
    X_offense = np.zeros((n_stints, n_players))
    X_defense = np.zeros((n_stints, n_players))
    Y = (stints_df['points_scored'] / stints_df['possessions']) * 100.0  # Points per 100 possessions

    for i, row in stints_df.iterrows():
        for off_p in row['offense_lineup'].split(','):
            if off_p in player_to_idx:
                X_offense[i, player_to_idx[off_p]] = 1.0
                
        for def_p in row['defense_lineup'].split(','):
            if def_p in player_to_idx:
                X_defense[i, player_to_idx[def_p]] = -1.0

    # Combine matrices: Offense (+1), Defense (-1)
    X_full = np.hstack([X_offense, X_defense])

    # Fit Ridge Regression model
    model = Ridge(alpha=alpha, fit_intercept=True)
    model.fit(X_full, Y)

    # Extract player weights
    off_rapm = model.coef_[:n_players]
    def_rapm = model.coef_[n_players:]
    total_rapm = off_rapm + def_rapm

    # Build results table
    rapm_df = pd.DataFrame({
        'season': season,
        'player_name': sorted_players,
        'offense_rapm': np.round(off_rapm, 2),
        'defense_rapm': np.round(def_rapm, 2),
        'total_rapm': np.round(total_rapm, 2)
    }).sort_values(by='total_rapm', ascending=False)

    # Save outputs back into SQLite
    cursor = conn.cursor()
    cursor.execute("DELETE FROM rapm_ratings WHERE season = ?", (season,))
    
    for _, row in rapm_df.iterrows():
        cursor.execute("""
        INSERT INTO rapm_ratings (season, player_name, offense_rapm, defense_rapm, total_rapm)
        VALUES (?, ?, ?, ?, ?)
        """, (row['season'], row['player_name'], row['offense_rapm'], row['defense_rapm'], row['total_rapm']))

    conn.commit()
    conn.close()

    logging.info("RAPM calculation complete! Top 10 Players:")
    print(rapm_df.head(10).to_string(index=False))

# ==========================================
# 4. EXECUTION RUNNER
# ==========================================
if __name__ == "__main__":
    init_db()
    
    # Define full season date range (e.g., 2025-11-01 to 2026-04-30)
    season_year = 2026
    start_date = f"{season_year - 1}-11-03"
    end_date = f"{season_year}-04-15"
    
    # Generate list of YYYY-MM-DD date strings
    date_list = pd.date_range(start=start_date, end=end_date).strftime('%Y-%m-%d').tolist()
    
    logging.info(f"Starting ingestion for {len(date_list)} dates from {start_date} to {end_date}...")
    
    for date_str in date_list:
        fetch_and_store_date(date_str)
        
    # Run RAPM across all collected season stints
    calculate_and_save_rapm(season=season_year, alpha=50.0)