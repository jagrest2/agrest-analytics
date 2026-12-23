"""
College Basketball Offensive and Defensive Efficiency Calculator
Calculates player and team efficiencies while excluding garbage time
"""

import requests
import pandas as pd
import numpy as np
from typing import List, Dict, Tuple, Optional
import json
from datetime import datetime
import warnings

warnings.filterwarnings('ignore')


class BasketballEfficiencyCalculator:
    """Calculate offensive and defensive efficiencies for college basketball games."""
    
    # Division 1 conferences for filtering
    D1_CONFERENCES = {
        'ACC', 'American', 'ASUN', 'Atlantic 10', 'Big 12', 'Big East', 'Big Sky',
        'Big South', 'Big Ten', 'Big West', 'Colonial', 'Conference USA', 'Horizon',
        'Ivy League', 'MAC', 'MEAC', 'Mid-American', 'Missouri Valley', 'Mountain West',
        'Northeast', 'Ohio Valley', 'Patriot', 'Southland', 'Sun Belt', 'Summit',
        'Sunbelt', 'WAC', 'WCC', 'Pac-12', 'Pac 12', 'SEC'
    }
    
    def __init__(self, 
                 api_base_url: str = "https://collegebasketballdata.com/exporter/plays/game",
                 games_api_url: str = "https://collegebasketballdata.com/exporter/games"):
        """Initialize the calculator with API endpoints."""
        self.api_base_url = api_base_url
        self.games_api_url = games_api_url
        self.plays_data = []
        self.games_data = {}
        
    def fetch_games_by_date_range(self, start_date: str, end_date: str) -> List[str]:
        """
        Fetch all game IDs within a date range.
        
        Args:
            start_date: Start date in format 'YYYY-MM-DD' (e.g., '2023-11-01')
            end_date: End date in format 'YYYY-MM-DD' (e.g., '2024-04-15')
            
        Returns:
            List of game IDs found in the date range
        """
        try:
            # Try to fetch games data
            response = requests.get(self.games_api_url, timeout=60)
            response.raise_for_status()
            
            data = response.json()
            
            # Parse the data
            if isinstance(data, list):
                games_df = pd.json_normalize(data)
            else:
                games_df = pd.json_normalize([data])
            
            # Convert date columns
            date_columns = [col for col in games_df.columns if 'date' in col.lower()]
            for col in date_columns:
                try:
                    games_df[col] = pd.to_datetime(games_df[col])
                except:
                    pass
            
            # Filter by date range
            start = pd.to_datetime(start_date)
            end = pd.to_datetime(end_date)
            
            # Look for date column
            date_col = None
            for col in ['GameStartDate', 'StartDate', 'Date', 'gameStartDate']:
                if col in games_df.columns:
                    date_col = col
                    break
            
            if date_col is None:
                print("Warning: Could not find date column in games data")
                print(f"Available columns: {games_df.columns.tolist()}")
                return []
            
            # Filter games in date range
            mask = (games_df[date_col] >= start) & (games_df[date_col] <= end)
            filtered_games = games_df[mask]
            
            # Extract game IDs
            game_id_col = None
            for col in ['Id', 'GameId', 'id', 'gameId']:
                if col in filtered_games.columns:
                    game_id_col = col
                    break
            
            if game_id_col is None:
                print("Warning: Could not find game ID column")
                print(f"Available columns: {filtered_games.columns.tolist()}")
                return []
            
            game_ids = filtered_games[game_id_col].astype(str).tolist()
            
            print(f"✓ Found {len(game_ids)} games between {start_date} and {end_date}")
            return game_ids
            
        except requests.exceptions.RequestException as e:
            print(f"✗ Error fetching games list: {str(e)}")
            print("  Trying alternative approach...")
            return self._fetch_games_by_season(start_date, end_date)
    
    def _fetch_games_by_season(self, start_date: str, end_date: str) -> List[str]:
        """
        Alternative method to fetch games by season/tournament.
        
        Args:
            start_date: Start date
            end_date: End date
            
        Returns:
            List of game IDs
        """
        try:
            # Try fetching by season (common pattern: /exporter/games/season/{year})
            start_dt = pd.to_datetime(start_date)
            end_dt = pd.to_datetime(end_date)
            
            years = set()
            # Add years that fall within the date range
            for year in range(start_dt.year, end_dt.year + 1):
                years.add(year)
            
            all_game_ids = []
            
            for year in sorted(years):
                # Try season endpoint
                season_url = f"{self.games_api_url}/season/{year}"
                
                try:
                    response = requests.get(season_url, timeout=30)
                    response.raise_for_status()
                    
                    data = response.json()
                    
                    if isinstance(data, list):
                        games_df = pd.json_normalize(data)
                    else:
                        games_df = pd.json_normalize([data])
                    
                    # Convert dates
                    for col in ['GameStartDate', 'StartDate', 'Date', 'gameStartDate']:
                        if col in games_df.columns:
                            try:
                                games_df[col] = pd.to_datetime(games_df[col])
                            except:
                                pass
                    
                    # Filter by date range
                    date_col = next((col for col in ['GameStartDate', 'StartDate', 'Date', 'gameStartDate'] 
                                   if col in games_df.columns), None)
                    
                    if date_col:
                        mask = (games_df[date_col] >= start_dt) & (games_df[date_col] <= end_dt)
                        filtered = games_df[mask]
                        
                        # Get game IDs
                        game_id_col = next((col for col in ['Id', 'GameId', 'id', 'gameId'] 
                                          if col in filtered.columns), None)
                        
                        if game_id_col:
                            game_ids = filtered[game_id_col].astype(str).tolist()
                            all_game_ids.extend(game_ids)
                            print(f"✓ Found {len(game_ids)} games for season {year}")
                
                except requests.exceptions.RequestException as e:
                    print(f"  - Season {year} request failed: {str(e)}")
                    continue
            
            print(f"✓ Total games found: {len(all_game_ids)}")
            return all_game_ids
            
        except Exception as e:
            print(f"✗ Error in alternative fetch: {str(e)}")
            return []
    
    def fetch_game_plays(self, game_id: str) -> Optional[pd.DataFrame]:
        """
        Fetch play-by-play data for a specific game.
        
        Args:
            game_id: The game ID to fetch
            
        Returns:
            DataFrame with plays data or None if fetch fails
        """
        try:
            url = f"{self.api_base_url}/{game_id}"
            response = requests.get(url, timeout=30)
            response.raise_for_status()
            
            data = response.json()
            
            if isinstance(data, list):
                plays_df = pd.json_normalize(data)
            else:
                plays_df = pd.json_normalize([data])
            
            print(f"✓ Fetched {len(plays_df)} plays for game {game_id}")
            return plays_df
            
        except requests.exceptions.RequestException as e:
            print(f"✗ Error fetching game {game_id}: {str(e)}")
            return None
    
    def is_d1_game(self, plays_df: pd.DataFrame) -> bool:
        """
        Check if both teams in the game are Division 1.
        
        Args:
            plays_df: DataFrame with game plays
            
        Returns:
            True if both teams are D1, False otherwise
        """
        if plays_df.empty:
            return False
        
        conferences = set()
        
        # Check home team conference
        if 'Conference' in plays_df.columns:
            conferences.update(plays_df['Conference'].dropna().unique())
        
        # Check opponent conference
        if 'OpponentConference' in plays_df.columns:
            conferences.update(plays_df['OpponentConference'].dropna().unique())
        
        # Check if both conferences are D1
        for conf in conferences:
            if pd.notna(conf) and str(conf).strip() not in self.D1_CONFERENCES:
                return False
        
        return len(conferences) >= 2 or len(conferences) == 1  # Both teams should be D1
    
    def filter_garbage_time(self, plays_df: pd.DataFrame) -> pd.DataFrame:
        """
        Filter out garbage time plays using the formula: 10 + 3 * minutes_remaining.
        A play is considered garbage time if the game is not competitive at that point.
        
        Args:
            plays_df: DataFrame with game plays
            
        Returns:
            Filtered DataFrame excluding garbage time
        """
        if plays_df.empty:
            return plays_df
        
        plays_df = plays_df.copy()
        
        # Calculate minutes remaining from SecondsRemaining
        if 'SecondsRemaining' in plays_df.columns:
            plays_df['MinutesRemaining'] = plays_df['SecondsRemaining'] / 60
        elif 'Clock' in plays_df.columns:
            # Parse clock format MM:SS
            plays_df['MinutesRemaining'] = plays_df['Clock'].apply(self._parse_clock)
        else:
            print("Warning: Could not calculate minutes remaining")
            return plays_df
        
        # Calculate score differential
        plays_df['ScoreDifferential'] = abs(
            pd.to_numeric(plays_df.get('HomeScore', 0), errors='coerce') - 
            pd.to_numeric(plays_df.get('AwayScore', 0), errors='coerce')
        )
        
        # Garbage time threshold: 10 + 3 * minutes_remaining
        plays_df['GarbageTimeThreshold'] = 10 + 3 * plays_df['MinutesRemaining']
        
        # Filter out garbage time (keep plays where score differential is within threshold)
        non_garbage = plays_df[plays_df['ScoreDifferential'] <= plays_df['GarbageTimeThreshold']]
        
        print(f"  Filtered garbage time: {len(plays_df) - len(non_garbage)} plays removed ({len(non_garbage)} plays remain)")
        
        return non_garbage.drop(['GarbageTimeThreshold', 'MinutesRemaining', 'ScoreDifferential'], axis=1)
    
    @staticmethod
    def _parse_clock(clock_str: str) -> float:
        """Parse clock string (MM:SS) to minutes."""
        try:
            if pd.isna(clock_str):
                return 0
            parts = str(clock_str).split(':')
            if len(parts) == 2:
                return float(parts[0]) + float(parts[1]) / 60
            return float(clock_str)
        except:
            return 0
    
    def count_possessions(self, plays_df: pd.DataFrame, team_id: str) -> int:
        """
        Count estimated possessions for a team.
        Possession estimate: FGA + 0.4*FTA - OR
        
        Args:
            plays_df: DataFrame with plays
            team_id: Team ID to count possessions for
            
        Returns:
            Estimated number of possessions
        """
        team_plays = plays_df[plays_df['TeamId'] == team_id]
        
        # Count field goal attempts
        fga = len(team_plays[team_plays['ShootingPlay'] == True])
        
        # Count free throw attempts (approximate from scoring plays)
        fta = len(team_plays[
            (team_plays['PlayType'].astype(str).str.contains('Free Throw', case=False, na=False))
        ])
        
        # Count offensive rebounds (subtract from possessions used)
        or_count = len(team_plays[
            (team_plays['PlayType'].astype(str).str.contains('Rebound', case=False, na=False)) &
            (team_plays['IsHomeTeam'].astype(bool) == (team_plays['TeamId'] == team_id))
        ])
        
        # Possession estimate
        possessions = max(1, fga + 0.4 * fta - or_count)
        return possessions
    
    def calculate_team_efficiency(self, plays_df: pd.DataFrame) -> pd.DataFrame:
        """
        Calculate offensive and defensive efficiency for teams.
        
        Args:
            plays_df: DataFrame with plays
            
        Returns:
            DataFrame with team efficiency stats
        """
        team_stats = []
        
        teams = set(plays_df['TeamId'].dropna().unique())
        
        for team_id in teams:
            team_name = plays_df[plays_df['TeamId'] == team_id]['Team'].iloc[0]
            conference = plays_df[plays_df['TeamId'] == team_id]['Conference'].iloc[0]
            
            team_plays = plays_df[plays_df['TeamId'] == team_id]
            opp_plays = plays_df[plays_df['OpponentId'] == team_id]
            
            # Points scored (offensive)
            team_points = pd.to_numeric(team_plays['ScoreValue'], errors='coerce').sum()
            
            # Points allowed (defensive)
            opp_points = pd.to_numeric(opp_plays['ScoreValue'], errors='coerce').sum()
            
            # Possessions
            team_possessions = self.count_possessions(team_plays, team_id)
            opp_possessions = self.count_possessions(opp_plays, team_id)
            
            # Efficiency (points per 100 possessions)
            offensive_efficiency = (team_points / team_possessions * 100) if team_possessions > 0 else 0
            defensive_efficiency = (opp_points / opp_possessions * 100) if opp_possessions > 0 else 0
            
            team_stats.append({
                'TeamId': team_id,
                'Team': team_name,
                'Conference': conference,
                'PointsScored': team_points,
                'PointsAllowed': opp_points,
                'Possessions': team_possessions,
                'OpponentPossessions': opp_possessions,
                'OffensiveEfficiency': offensive_efficiency,
                'DefensiveEfficiency': defensive_efficiency,
                'EfficiencyMargin': offensive_efficiency - defensive_efficiency
            })
        
        return pd.DataFrame(team_stats)
    
    def calculate_player_efficiency(self, plays_df: pd.DataFrame) -> pd.DataFrame:
        """
        Calculate offensive and defensive efficiency for players.
        
        Args:
            plays_df: DataFrame with plays
            
        Returns:
            DataFrame with player efficiency stats
        """
        player_stats = []
        
        # Extract player shooting data
        shooting_plays = plays_df[plays_df['ShootingPlay'] == True].copy()
        
        # Get unique players from Participants and ShotInfo
        players_involved = set()
        
        if 'Participants[0] Id' in shooting_plays.columns:
            players_involved.update(shooting_plays['Participants[0] Id'].dropna().unique())
        if 'ShotInfo Shooter Id' in shooting_plays.columns:
            players_involved.update(shooting_plays['ShotInfo Shooter Id'].dropna().unique())
        if 'Participants[1] Id' in shooting_plays.columns:
            players_involved.update(shooting_plays['Participants[1] Id'].dropna().unique())
        
        for player_id in players_involved:
            if pd.isna(player_id):
                continue
            
            # Find player shooting plays
            player_shots = shooting_plays[
                (shooting_plays['ShotInfo Shooter Id'] == player_id)
            ].copy()
            
            if player_shots.empty:
                continue
            
            player_name = player_shots['ShotInfo Shooter Name'].iloc[0]
            team_id = player_shots['TeamId'].iloc[0]
            team_name = player_shots['Team'].iloc[0]
            
            # Count made shots
            made_shots = len(player_shots[
                pd.to_numeric(player_shots.get('ShotInfo Made', 0), errors='coerce') == 1
            ])
            
            # Count attempts
            shot_attempts = len(player_shots)
            
            # Points scored (estimate: 2 or 3 pointer, count value if available)
            shot_values = pd.to_numeric(player_shots['ScoreValue'], errors='coerce')
            points_scored = shot_values.sum()
            
            # Assists
            assists = len(player_shots[
                pd.to_numeric(player_shots.get('ShotInfo Assisted', 0), errors='coerce') == 1
            ])
            
            # On-floor possessions (simplified: all shots they took)
            possessions = max(1, shot_attempts)
            
            # Efficiency metrics
            fg_percentage = (made_shots / shot_attempts * 100) if shot_attempts > 0 else 0
            scoring_efficiency = (points_scored / possessions * 100) if possessions > 0 else 0
            
            player_stats.append({
                'PlayerId': player_id,
                'PlayerName': player_name,
                'TeamId': team_id,
                'Team': team_name,
                'ShotAttempts': shot_attempts,
                'ShotsMade': made_shots,
                'FGPercentage': fg_percentage,
                'PointsScored': points_scored,
                'Assists': assists,
                'Possessions': possessions,
                'ScoringEfficiency': scoring_efficiency,
                'AssistRate': (assists / possessions * 100) if possessions > 0 else 0
            })
        
        return pd.DataFrame(player_stats).sort_values('ScoringEfficiency', ascending=False)
    
    def process_games(self, game_ids: List[str], max_games: Optional[int] = None) -> Tuple[pd.DataFrame, pd.DataFrame]:
        """
        Process multiple games and calculate efficiencies.
        
        Args:
            game_ids: List of game IDs to process
            max_games: Maximum number of games to process (None = all)
            
        Returns:
            Tuple of (team_stats_df, player_stats_df)
        """
        all_team_stats = []
        all_player_stats = []
        
        # Limit games if specified
        if max_games:
            game_ids = game_ids[:max_games]
        
        total_games = len(game_ids)
        successful_games = 0
        skipped_games = 0
        
        for idx, game_id in enumerate(game_ids, 1):
            print(f"\n[{idx}/{total_games}] Processing game: {game_id}")
            
            # Fetch plays
            plays_df = self.fetch_game_plays(game_id)
            if plays_df is None:
                skipped_games += 1
                continue
            
            # Check if D1 game
            if not self.is_d1_game(plays_df):
                print(f"  ✗ Not a D1 vs D1 game, skipping")
                skipped_games += 1
                continue
            
            print(f"  ✓ D1 game confirmed")
            
            # Filter garbage time
            plays_df = self.filter_garbage_time(plays_df)
            
            if plays_df.empty:
                print(f"  ✗ No plays remain after filtering")
                skipped_games += 1
                continue
            
            # Calculate team efficiency
            team_stats = self.calculate_team_efficiency(plays_df)
            all_team_stats.append(team_stats)
            
            # Calculate player efficiency
            player_stats = self.calculate_player_efficiency(plays_df)
            all_player_stats.append(player_stats)
            
            print(f"  ✓ Calculated stats for {len(team_stats)} teams and {len(player_stats)} players")
            successful_games += 1
        
        # Combine all stats
        team_stats_combined = pd.concat(all_team_stats, ignore_index=True) if all_team_stats else pd.DataFrame()
        player_stats_combined = pd.concat(all_player_stats, ignore_index=True) if all_player_stats else pd.DataFrame()
        
        # Print summary
        print("\n" + "=" * 80)
        print(f"PROCESSING SUMMARY")
        print("=" * 80)
        print(f"Total games processed: {successful_games}/{total_games}")
        print(f"Skipped games: {skipped_games}")
        print(f"Success rate: {successful_games/total_games*100:.1f}%")
        print(f"Teams analyzed: {len(team_stats_combined)}")
        print(f"Players analyzed: {len(player_stats_combined)}")
        
        return team_stats_combined, player_stats_combined
    
    def process_date_range(self, 
                          start_date: str, 
                          end_date: str,
                          max_games: Optional[int] = None,
                          verbose: bool = True) -> Tuple[pd.DataFrame, pd.DataFrame]:
        """
        Process all games within a date range (Nov 1 - Apr 15 season format).
        
        Args:
            start_date: Start date in format 'YYYY-MM-DD' (e.g., '2023-11-01')
            end_date: End date in format 'YYYY-MM-DD' (e.g., '2024-04-15')
            max_games: Maximum number of games to process (None = all)
            verbose: Print detailed progress
            
        Returns:
            Tuple of (team_stats_df, player_stats_df)
        """
        print("=" * 80)
        print(f"FETCHING GAMES: {start_date} to {end_date}")
        print("=" * 80)
        
        # Fetch game IDs
        game_ids = self.fetch_games_by_date_range(start_date, end_date)
        
        if not game_ids:
            print("✗ No games found in date range")
            return pd.DataFrame(), pd.DataFrame()
        
        print(f"\n✓ Processing {len(game_ids)} games...")
        
        # Process games
        return self.process_games(game_ids, max_games=max_games)
    
    def process_season(self, 
                      season_year: int,
                      max_games: Optional[int] = None,
                      verbose: bool = True) -> Tuple[pd.DataFrame, pd.DataFrame]:
        """
        Process all games for a college basketball season (Nov 1 - Apr 15).
        
        Args:
            season_year: Starting year of season (e.g., 2023 for 2023-24 season)
            max_games: Maximum number of games to process (None = all)
            verbose: Print detailed progress
            
        Returns:
            Tuple of (team_stats_df, player_stats_df)
        """
        # Basketball season runs Nov 1 of season_year to Apr 15 of season_year+1
        start_date = f"{season_year}-11-01"
        end_date = f"{season_year + 1}-04-15"
        
        print("=" * 80)
        print(f"PROCESSING SEASON: {season_year}-{season_year + 1}")
        print("=" * 80)
        
        return self.process_date_range(start_date, end_date, max_games=max_games, verbose=verbose)
    
    def export_results(self, team_stats: pd.DataFrame, player_stats: pd.DataFrame, 
                       output_prefix: str = "basketball_efficiency"):
        """
        Export results to CSV files.
        
        Args:
            team_stats: Team efficiency statistics
            player_stats: Player efficiency statistics
            output_prefix: Prefix for output files
        """
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        
        team_file = f"{output_prefix}_teams_{timestamp}.csv"
        player_file = f"{output_prefix}_players_{timestamp}.csv"
        
        if not team_stats.empty:
            team_stats.to_csv(team_file, index=False)
            print(f"\n✓ Exported team stats to {team_file}")
        
        if not player_stats.empty:
            player_stats.to_csv(player_file, index=False)
            print(f"✓ Exported player stats to {player_file}")
        
        return team_file, player_file


def main():
    """
    Main execution function.
    
    This script now supports three modes:
    1. Individual game IDs (manual)
    2. Date range (custom dates)
    3. Full season (Nov 1 - Apr 15 automatic)
    """
    
    # Initialize calculator
    calc = BasketballEfficiencyCalculator()
    
    print("\n" + "=" * 80)
    print("COLLEGE BASKETBALL EFFICIENCY CALCULATOR - BULK DATA MODE")
    print("=" * 80)
    
    # ========================================================================
    # MODE 1: PROCESS A FULL SEASON (RECOMMENDED)
    # ========================================================================
    # Process 2023-24 season (Nov 1, 2023 - Apr 15, 2024)
    team_stats, player_stats = calc.process_season(season_year=2025, max_games=None)
    
    # ========================================================================
    # MODE 2: PROCESS CUSTOM DATE RANGE
    # ========================================================================
    # Uncomment to use instead of MODE 1:
    # team_stats, player_stats = calc.process_date_range(
    #     start_date="2023-11-01",
    #     end_date="2024-04-15",
    #     max_games=None  # Set to a number to limit (e.g., 100 for first 100 games)
    # )
    
    # ========================================================================
    # MODE 3: PROCESS INDIVIDUAL GAME IDS (LEGACY)
    # ========================================================================
    # Uncomment to use instead of MODE 1:
    # game_ids = [
    #     "YOUR_GAME_ID_1",
    #     "YOUR_GAME_ID_2",
    # ]
    # team_stats, player_stats = calc.process_games(game_ids)
    
    # ========================================================================
    # DISPLAY AND EXPORT RESULTS
    # ========================================================================
    
    # Display results
    print("\n" + "=" * 80)
    print("TEAM EFFICIENCY RESULTS")
    print("=" * 80)
    if not team_stats.empty:
        # Show average efficiencies
        print(f"\nTeam Count: {len(team_stats)}")
        print(f"Average Offensive Efficiency: {team_stats['OffensiveEfficiency'].mean():.1f}")
        print(f"Average Defensive Efficiency: {team_stats['DefensiveEfficiency'].mean():.1f}")
        print("\nTop 20 Teams by Offensive Efficiency:")
        print("-" * 80)
        top_offense = team_stats.nlargest(20, 'OffensiveEfficiency')
        print(top_offense[['Team', 'Conference', 'OffensiveEfficiency', 
                          'DefensiveEfficiency', 'EfficiencyMargin']].to_string(index=False))
        
        print("\n\nTop 20 Teams by Efficiency Margin:")
        print("-" * 80)
        top_margin = team_stats.nlargest(20, 'EfficiencyMargin')
        print(top_margin[['Team', 'Conference', 'OffensiveEfficiency', 
                         'DefensiveEfficiency', 'EfficiencyMargin']].to_string(index=False))
    
    print("\n" + "=" * 80)
    print("PLAYER EFFICIENCY RESULTS")
    print("=" * 80)
    if not player_stats.empty:
        print(f"\nPlayer Count: {len(player_stats)}")
        
        # Top scorers
        print("\nTop 20 Scorers:")
        print("-" * 80)
        top_scorers = player_stats.nlargest(20, 'PointsScored')
        print(top_scorers[['PlayerName', 'Team', 'ShotAttempts', 'PointsScored', 'FGPercentage']].to_string(index=False))
        
        # Most efficient (min 10 attempts)
        print("\n\nMost Efficient Scorers (min 10 shot attempts):")
        print("-" * 80)
        efficient = player_stats[player_stats['ShotAttempts'] >= 10]
        if not efficient.empty:
            top_efficient = efficient.nlargest(20, 'ScoringEfficiency')
            print(top_efficient[['PlayerName', 'Team', 'ShotAttempts', 'FGPercentage', 
                                'ScoringEfficiency']].to_string(index=False))
    
    # Export results
    if not team_stats.empty or not player_stats.empty:
        print("\n" + "=" * 80)
        print("EXPORTING RESULTS")
        print("=" * 80)
        calc.export_results(team_stats, player_stats, output_prefix="season_bulk")


if __name__ == "__main__":
    main()