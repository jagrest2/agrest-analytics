
from pathlib import Path
from collections import Counter, defaultdict
import json
import re
import unicodedata

import pandas as pd


# ============================================================
# AGREST ANALYTICS — COLLEGE BASKETBALL PLAYER MINUTES
# ============================================================

DATA_DIR = Path("app/pbp2")
INPUT_FILE = DATA_DIR / "plays_d1_only.csv"

OUTPUT_GAME = DATA_DIR / "player_minutes_by_game.csv"
OUTPUT_PERIOD = DATA_DIR / "player_minutes_by_period.csv"
OUTPUT_QUALITY = DATA_DIR / "player_minutes_quality.csv"
OUTPUT_INTERVALS = DATA_DIR / "player_minutes_intervals.csv"



# Regulation periods are 20 minutes; overtime periods are 5.
def period_length(period):
    return 1200 if int(period) in (1, 2) else 300


def parse_json_list(value):
    if not isinstance(value, str):
        return []

    try:
        result = json.loads(value)
        return result if isinstance(result, list) else []
    except (json.JSONDecodeError, TypeError):
        return []

def normalize_player_name(name):
    """Normalize accents, spacing, and capitalization for player matching."""
    if not isinstance(name, str) or not name.strip():
        return ""

    name = unicodedata.normalize("NFKD", name)
    name = "".join(
        char for char in name
        if not unicodedata.combining(char)
    )

    name = name.casefold()
    name = re.sub(r"[^a-z0-9]+", " ", name)

    return " ".join(name.split())


def normalize_team_name(name):
    """Normalize team names for safer alias matching."""
    if not isinstance(name, str) or not name.strip():
        return ""

    name = unicodedata.normalize("NFKD", name)
    name = "".join(
        char for char in name
        if not unicodedata.combining(char)
    )

    name = name.casefold()
    name = re.sub(r"[^a-z0-9]+", " ", name)

    return " ".join(name.split())



def parse_substitution(play_text):
    """
    Examples:
      Player Name subbing in for Georgia Tech
      Player Name subbing out for SE Louisiana
    """
    if not isinstance(play_text, str):
        return None

    match = re.match(
        r"^\s*(.*?)\s+subbing\s+(in|out)\s+for\s+(.+?)\s*$",
        play_text,
        flags=re.IGNORECASE
    )

    if not match:
        return None

    player_name = match.group(1).strip()
    action = match.group(2).lower()
    team_label = match.group(3).strip()

    if not player_name or not team_label:
        return None

    return {
        "player": player_name,
        "action": action,
        "team_label": team_label
    }


def player_team_name(player):
    """Read a player's team from an on-floor player dictionary."""
    value = player.get("team")

    if isinstance(value, dict):
        value = value.get("name")

    if value is None:
        return None

    value = str(value).strip()
    return value or None



def lineup_from_snapshot(players, team_by_player):
    """Convert a 10-player snapshot into two five-player lineups."""
    result = defaultdict(set)

    # Normalize player names in the team lookup.
    normalized_team_lookup = {
        normalize_player_name(name): team
        for name, team in team_by_player.items()
    }

    for player in players:
        name = player.get("name")
        if not name:
            return None

        normalized_name = normalize_player_name(name)
        team = normalized_team_lookup.get(normalized_name)

        if not team:
            return None

        result[team].add(name)

    if len(result) != 2:
        return None

    if any(len(result[team]) != 5 for team in result):
        return None

    return {team: set(names) for team, names in result.items()}


def build_team_aliases(team_by_player):
    """Map team names in substitution text to snapshot team names."""
    aliases = {
        "Saint Francis": "St. Francis (PA)"
    }

    for team in team_by_player.values():
        aliases[team.casefold().strip()] = team

    return aliases



def build_substitution_events(game_rows, team_aliases):
    """
    Build substitution events grouped by period and game clock.
    Normalize team labels before matching aliases.
    """
    events = {}

    normalized_aliases = {
        normalize_team_name(alias): team
        for alias, team in team_aliases.items()
    }

    for _, row in game_rows.iterrows():
        parsed = parse_substitution(row.get("playText"))

        if parsed is None:
            continue

        try:
            period = int(row["period"])
            seconds = int(row["secondsRemaining"])
        except (ValueError, TypeError):
            continue

        team_key = normalize_team_name(parsed["team_label"])
        team = normalized_aliases.get(team_key)

        if team is None:
            raise ValueError(
                "Could not match substitution team "
                f"'{parsed['team_label']}' to a team in the snapshots."
            )

        events.setdefault(period, {})
        events[period].setdefault(seconds, {})
        events[period][seconds].setdefault(
            team, {"in": [], "out": []}
        )

        events[period][seconds][team][parsed["action"]].append(
            parsed["player"]
        )

    return events




def apply_substitutions(lineups, changes, reverse=False):
    """Apply substitutions using normalized player-name matching."""
    updated = {
        team: set(players)
        for team, players in lineups.items()
    }

    for team, change in changes.items():
        if team not in updated:
            raise ValueError(f"Unknown team in substitution: {team}")

        entering = list(change["in"])
        exiting = list(change["out"])

        entering_norm = [normalize_player_name(p) for p in entering]
        exiting_norm = [normalize_player_name(p) for p in exiting]

        if len(set(entering_norm)) != len(entering_norm):
            raise ValueError(
                f"Duplicate incoming player for {team}: {entering}"
            )

        if len(set(exiting_norm)) != len(exiting_norm):
            raise ValueError(
                f"Duplicate outgoing player for {team}: {exiting}"
            )

        # If a player is both entering and exiting at the same
        # timestamp, cancel that player's two actions. Their net
        # effect on the lineup is zero.
        overlapping = set(entering_norm) & set(exiting_norm)

        if overlapping:
            entering = [
                p for p in entering
                if normalize_player_name(p) not in overlapping
            ]
            exiting = [
                p for p in exiting
                if normalize_player_name(p) not in overlapping
            ]

            entering_norm = [
                normalize_player_name(p) for p in entering
            ]
            exiting_norm = [
                normalize_player_name(p) for p in exiting
            ]

        if len(entering) != len(exiting):
            raise ValueError(
                f"Unequal substitutions for {team}: "
                f"{len(entering)} in, {len(exiting)} out."
            )

        current = updated[team]
        current_by_norm = {
            normalize_player_name(p): p for p in current
        }

        if reverse:
            remove_names = entering
            add_names = exiting
        else:
            remove_names = exiting
            add_names = entering

        remove_norm = [normalize_player_name(p) for p in remove_names]
        add_norm = [normalize_player_name(p) for p in add_names]

        missing = [
            name for name, norm in zip(remove_names, remove_norm)
            if norm not in current_by_norm
        ]
        if missing:
            raise ValueError(
                f"Substitution conflict for {team}: "
                f"players expected on court but missing: {missing}"
            )

        already_present = [
            name for name, norm in zip(add_names, add_norm)
            if norm in current_by_norm
            and norm not in set(remove_norm)
        ]
        if already_present:
            raise ValueError(
                f"Substitution conflict for {team}: "
                f"players already on court: {already_present}"
            )

    # Apply the validated changes.
    for team, change in changes.items():
        current = updated[team]

        entering = list(change["in"])
        exiting = list(change["out"])

        if reverse:
            remove_names = entering
            add_names = exiting
        else:
            remove_names = exiting
            add_names = entering

        remove_norm = {normalize_player_name(p) for p in remove_names}

        # Remove the actual spelling already present in the lineup.
        current.difference_update({
            p for p in current
            if normalize_player_name(p) in remove_norm
        })

        current.update(add_names)

    for team, players in updated.items():
        if len({normalize_player_name(p) for p in players}) != 5:
            raise ValueError(
                f"{team} does not have exactly 5 unique players "
                f"after substitution."
            )

    return updated



def find_anchor(period_rows, period_events, team_by_player):
    """
    Find a complete 10-player snapshot away from substitution times.

    Prefer the most frequently observed lineup at a timestamp, using
    distance from the middle of the period as a tie-breaker.
    """
    length = period_length(period_rows["period"].iloc[0])

    eligible = []

    for _, row in period_rows.iterrows():
        try:
            seconds = int(row["secondsRemaining"])
        except (ValueError, TypeError):
            continue

        if not (0 < seconds < length):
            continue

        if seconds in period_events:
            continue

        players = row["lineup"]

        if len(players) != 10:
            continue

        lineups = lineup_from_snapshot(players, team_by_player)

        if lineups is None:
            continue

        signature = tuple(
            sorted(
                (team, tuple(sorted(names)))
                for team, names in lineups.items()
            )
        )

        eligible.append({
            "seconds": seconds,
            "lineups": lineups,
            "signature": signature
        })

    if not eligible:
        raise ValueError(
            "No complete 10-player snapshot away from substitutions."
        )

    counts = Counter(
        (item["seconds"], item["signature"])
        for item in eligible
    )

    midpoint = length / 2

    best = max(
        eligible,
        key=lambda item: (
            counts[(item["seconds"], item["signature"])],
            -abs(item["seconds"] - midpoint)
        )
    )

    return best["seconds"], best["lineups"]


def reconstruct_period(
    game_id,
    period,
    period_rows,
    period_events,
    team_by_player
):
    """
    Reconstruct all intervals in one period from a complete anchor.

    Each interval has:
      start_seconds > end_seconds

    The lineup applies throughout that interval.
    """
    length = period_length(period)

    anchor_seconds, anchor_lineups = find_anchor(
        period_rows, period_events, team_by_player
    )

    intervals = []

    # ----------------------------------------
    # Reconstruct BACKWARD from the anchor.
    # ----------------------------------------
    current = {
        team: set(players)
        for team, players in anchor_lineups.items()
    }

    previous = anchor_seconds

    earlier_times = sorted(
        seconds
        for seconds in period_events
        if anchor_seconds < seconds < length
    )

    for seconds in earlier_times:
        # The current lineup applies from this event down to
        # the previous timestamp in game-clock order.
        intervals.append({
            "game_id": game_id,
            "period": period,
            "start_seconds": seconds,
            "end_seconds": previous,
            "lineups": {
                team: set(players)
                for team, players in current.items()
            }
        })

        current = apply_substitutions(
            current, period_events[seconds], reverse=True
        )

        previous = seconds

    # Opening interval: from the start of the period to
    # the earliest reconstructed substitution.
    intervals.append({
        "game_id": game_id,
        "period": period,
        "start_seconds": length,
        "end_seconds": previous,
        "lineups": {
            team: set(players)
            for team, players in current.items()
        }
    })

    # If there are substitutions at the start of the period,
    # the reconstructed opening lineup should be AFTER those changes.
    if length in period_events:
        for team, change in period_events[length].items():
            entering = set(change["in"])
            exiting = set(change["out"])

            if not entering.issubset(current[team]):
                raise ValueError(
                    f"Opening lineup conflict for {team}: "
                    f"expected incoming players {sorted(entering)}."
                )

            if not exiting.isdisjoint(current[team]):
                raise ValueError(
                    f"Opening lineup conflict for {team}: "
                    f"outgoing players still present {sorted(exiting & current[team])}."
                )

    # ----------------------------------------
    # Reconstruct FORWARD from the anchor.
    # ----------------------------------------
    current = {
        team: set(players)
        for team, players in anchor_lineups.items()
    }

    previous = anchor_seconds

    later_times = sorted(
        (
            seconds
            for seconds in period_events
            if 0 < seconds < anchor_seconds
        ),
        reverse=True
    )

    for seconds in later_times:
        intervals.append({
            "game_id": game_id,
            "period": period,
            "start_seconds": previous,
            "end_seconds": seconds,
            "lineups": {
                team: set(players)
                for team, players in current.items()
            }
        })

        current = apply_substitutions(
            current, period_events[seconds], reverse=False
        )

        previous = seconds

    # Final interval to the end of the period.
    intervals.append({
        "game_id": game_id,
        "period": period,
        "start_seconds": previous,
        "end_seconds": 0,
        "lineups": {
            team: set(players)
            for team, players in current.items()
        }
    })

    # Validate coverage and interval lengths.
    for interval in intervals:
        if interval["start_seconds"] <= interval["end_seconds"]:
            raise ValueError("Invalid interval boundaries.")

        for team, players in interval["lineups"].items():
            if len(players) != 5:
                raise ValueError(
                    f"{team} does not have five players in an interval."
                )

    covered = sum(
        interval["start_seconds"] - interval["end_seconds"]
        for interval in intervals
    )

    if covered != length:
        raise ValueError(
            f"Period {period} covers {covered} seconds; "
            f"expected {length}."
        )

    return intervals, anchor_seconds


def validate_snapshots(period_rows, intervals, period_events, team_by_player):
    """Compare reconstructed lineups with complete snapshots."""
    checks = []

    for _, row in period_rows.iterrows():
        try:
            seconds = int(row["secondsRemaining"])
        except (ValueError, TypeError):
            continue

        # Skip boundary and substitution timestamps because snapshot
        # timing may be ambiguous at those points.
        if seconds in period_events or seconds <= 0:
            continue

        if len(row["lineup"]) != 10:
            continue

        observed = lineup_from_snapshot(
            row["lineup"], team_by_player
        )

        if observed is None:
            continue

        matching = [
            interval for interval in intervals
            if interval["start_seconds"] >= seconds
            and interval["end_seconds"] < seconds
        ]

        if not matching:
            continue

        interval = matching[0]

        for team, observed_players in observed.items():
            expected_players = interval["lineups"].get(team, set())

            checks.append({
                "seconds_remaining": seconds,
                "team": team,
                "match": observed_players == expected_players,
                "observed": sorted(observed_players),
                "expected": sorted(expected_players)
            })

    return checks


def process_game(game_id, game_rows):
    """Process all periods in one game."""
    game_rows = game_rows.copy()
    game_rows["lineup"] = game_rows["on_floor"].apply(parse_json_list)

    # Build player-to-team mappings using the snapshots.
    player_team_counts = defaultdict(Counter)

    for players in game_rows["lineup"]:
        for player in players:
            name = player.get("name")
            team = player_team_name(player)

            if name and team:
                player_team_counts[name][team] += 1

    team_by_player = {
        name: counts.most_common(1)[0][0]
        for name, counts in player_team_counts.items()
        if counts
    }

    if len(set(team_by_player.values())) < 2:
        raise ValueError("Could not identify both teams from snapshots.")

    aliases = build_team_aliases(team_by_player)

    # Parse all substitutions for this game.
    events_by_period = build_substitution_events(game_rows, aliases)

    all_intervals = []
    quality_rows = []
    period_minute_rows = []

    periods = sorted(
        int(value)
        for value in game_rows["period"].dropna().unique()
    )

    for period in periods:
        period_rows = game_rows[
            game_rows["period"].astype(int) == period
        ].copy()

        period_events = events_by_period.get(period, {})

        try:
            intervals, anchor = reconstruct_period(
                game_id,
                period,
                period_rows,
                period_events,
                team_by_player
            )

            snapshot_checks = validate_snapshots(
                period_rows,
                intervals,
                period_events,
                team_by_player
            )

            matches = sum(check["match"] for check in snapshot_checks)
            mismatches = len(snapshot_checks) - matches

            # A game can pass time totals and still have incorrect
            # player assignments. Flag weak snapshot agreement.
            if len(snapshot_checks) == 0:
                status = "REVIEW - no snapshot checks"
            elif mismatches / len(snapshot_checks) > 0.20:
                status = "REVIEW - snapshot mismatches"
            else:
                status = "PASS - time and snapshot checks"

            quality_rows.append({
                "game_id": game_id,
                "period": period,
                "anchor_seconds": anchor,
                "seconds_covered": sum(
                    x["start_seconds"] - x["end_seconds"]
                    for x in intervals
                ),
                "expected_seconds": period_length(period),
                "snapshot_checks": len(snapshot_checks),
                "snapshot_matches": matches,
                "snapshot_mismatches": mismatches,
                "status": status,
                "error": ""
            })

            all_intervals.extend(intervals)

            # Calculate minutes for each player in this period.
            player_seconds = defaultdict(int)

            for interval in intervals:
                duration = (
                    interval["start_seconds"]
                    - interval["end_seconds"]
                )

                for team, players in interval["lineups"].items():
                    for player in players:
                        player_seconds[(team, player)] += duration

            for (team, player), seconds in player_seconds.items():
                period_minute_rows.append({
                    "game_id": game_id,
                    "period": period,
                    "team": team,
                    "player": player,
                    "seconds": seconds,
                    "minutes": seconds / 60
                })

        except Exception as exc:
            quality_rows.append({
                "game_id": game_id,
                "period": period,
                "anchor_seconds": None,
                "seconds_covered": None,
                "expected_seconds": period_length(period),
                "snapshot_checks": 0,
                "snapshot_matches": 0,
                "snapshot_mismatches": 0,
                "status": "FAILED",
                "error": str(exc)
            })

    return all_intervals, period_minute_rows, quality_rows


def main():
    if not INPUT_FILE.exists():
        raise FileNotFoundError(
            f"Could not find {INPUT_FILE.resolve()}. "
            "Check your project folder and CSV filename."
        )

    print(f"Reading {INPUT_FILE} ...")
    df = pd.read_csv(INPUT_FILE)

    required = {
        "sourceId",
        "period",
        "secondsRemaining",
        "playText",
        "on_floor"
    }

    missing = required - set(df.columns)

    if missing:
        raise ValueError(
            f"Missing required columns in plays.csv: {sorted(missing)}"
        )

    # Existing data uses the first nine characters of sourceId
    # as the game identifier.
    df["game_id"] = (
        df["sourceId"].astype(str).str[:9]
    )

    df = df[
        df["game_id"].str.fullmatch(r"\d{9}", na=False)
    ].copy()

    game_ids = sorted(df["game_id"].unique())

    print(f"Found {len(game_ids)} games.")

    all_interval_rows = []
    all_period_minutes = []
    all_quality_rows = []

    for number, game_id in enumerate(game_ids, start=1):
        game_rows = df[df["game_id"] == game_id].copy()

        try:
            intervals, period_minutes, quality = process_game(
                game_id, game_rows
            )

            all_period_minutes.extend(period_minutes)
            all_quality_rows.extend(quality)

            for interval in intervals:
                for team, players in interval["lineups"].items():
                    all_interval_rows.append({
                        "game_id": game_id,
                        "period": interval["period"],
                        "start_seconds": interval["start_seconds"],
                        "end_seconds": interval["end_seconds"],
                        "duration_seconds": (
                            interval["start_seconds"]
                            - interval["end_seconds"]
                        ),
                        "team": team,
                        "players": json.dumps(sorted(players))
                    })

        except Exception as exc:
            all_quality_rows.append({
                "game_id": game_id,
                "period": None,
                "anchor_seconds": None,
                "seconds_covered": None,
                "expected_seconds": None,
                "snapshot_checks": 0,
                "snapshot_matches": 0,
                "snapshot_mismatches": 0,
                "status": "FAILED - game",
                "error": str(exc)
            })

        if number % 100 == 0 or number == len(game_ids):
            print(f"Processed {number}/{len(game_ids)} games.")

    period_df = pd.DataFrame(all_period_minutes)
    quality_df = pd.DataFrame(all_quality_rows)
    interval_df = pd.DataFrame(all_interval_rows)

    # Aggregate periods into total minutes per player per game.
    if not period_df.empty:
        game_df = (
            period_df.groupby(
                ["game_id", "team", "player"],
                as_index=False
            )
            .agg(
                seconds=("seconds", "sum"),
                minutes=("minutes", "sum"),
                periods_played=("period", "nunique")
            )
        )

        game_df["minutes"] = game_df["minutes"].round(4)

    else:
        game_df = pd.DataFrame(
            columns=[
                "game_id", "team", "player",
                "seconds", "minutes", "periods_played"
            ]
        )

    # Save all results.
    period_df.to_csv(OUTPUT_PERIOD, index=False)
    game_df.to_csv(OUTPUT_GAME, index=False)
    quality_df.to_csv(OUTPUT_QUALITY, index=False)
    interval_df.to_csv(OUTPUT_INTERVALS, index=False)

    print("\nFinished.")
    print(f"Player minutes by game: {OUTPUT_GAME}")
    print(f"Player minutes by period: {OUTPUT_PERIOD}")
    print(f"Quality report: {OUTPUT_QUALITY}")
    print(f"Reconstructed intervals: {OUTPUT_INTERVALS}")

    if not quality_df.empty:
        print("\nQuality summary:")
        print(quality_df["status"].value_counts().to_string())


if __name__ == "__main__":
    main()
