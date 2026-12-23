
import json
import re
from pathlib import Path
from collections import Counter, defaultdict

import pandas as pd


# ------------------------------------------------------------
# Configuration
# ------------------------------------------------------------

DATA_DIR = Path("app/pbp2")
INPUT_FILE = DATA_DIR / "plays_d1_only.csv"

OUTPUT_GAME = DATA_DIR / "player_minutes_by_game_v2.csv"
OUTPUT_PERIOD = DATA_DIR / "player_minutes_by_period_v2.csv"
OUTPUT_QUALITY = DATA_DIR / "player_minutes_quality_v2.csv"
OUTPUT_INTERVALS = DATA_DIR / "player_minutes_intervals_v2.csv"

REGULATION_SECONDS = 1200
OVERTIME_SECONDS = 300

# Avoid trusting very long gaps between observations without
# substitution evidence.
MAX_NO_SUB_GAP = 120


# ------------------------------------------------------------
# General helpers
# ------------------------------------------------------------

def norm(value):
    """Normalize names for matching while retaining display names."""
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip().casefold()


def period_length(period):
    return REGULATION_SECONDS if int(period) <= 2 else OVERTIME_SECONDS


def game_id_from_source(source_id):
    return str(source_id)[:9]


def parse_json(value):
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return None


# ------------------------------------------------------------
# Snapshot parser
# ------------------------------------------------------------

NAME_KEYS = {
    "name", "playername", "player_name", "fullname",
    "full_name", "displayname", "display_name"
}
TEAM_KEYS = {
    "team", "teamname", "team_name", "school",
    "schoolname", "school_name"
}


def get_key(obj, accepted_keys):
    """Find a value whose normalized key matches accepted_keys."""
    if not isinstance(obj, dict):
        return None

    for key, value in obj.items():
        compact = re.sub(r"[^a-z]", "", str(key).casefold())
        accepted = {
            re.sub(r"[^a-z]", "", k.casefold())
            for k in accepted_keys
        }
        if compact in accepted and value not in (None, ""):
            return value

    return None


def extract_team(team_value):
    """Convert common nested team objects to a team name."""
    if isinstance(team_value, dict):
        for key in ("name", "teamName", "team_name", "school"):
            value = get_key(team_value, {key})
            if value:
                return str(value).strip()
        return None

    if isinstance(team_value, str):
        return team_value.strip() or None

    return None


def parse_snapshot(value):
    """
    Return a list of (player_name, team_name) observations.

    Supports common structures such as:
      [{"name": "...", "team": "..."}]
      {"players": [...]}
      {"home": [...], "away": [...]}

    Returns [] if the format cannot be interpreted.
    """
    data = parse_json(value)
    if data is None:
        return []

    # Unwrap common containers.
    if isinstance(data, dict):
        unwrapped = None
        for key in ("players", "on_floor", "onFloor", "lineup"):
            candidate = get_key(data, {key})
            if isinstance(candidate, (list, dict)):
                unwrapped = candidate
                break
        if unwrapped is not None:
            data = unwrapped

    observations = []

    def walk(node, inherited_team=None):
        if isinstance(node, list):
            for item in node:
                walk(item, inherited_team)
            return

        if not isinstance(node, dict):
            return

        # Some formats store a team name as the dictionary key.
        team = extract_team(get_key(node, TEAM_KEYS)) or inherited_team
        name_value = get_key(node, NAME_KEYS)

        if name_value is not None:
            name = str(name_value).strip()
            if name and team:
                observations.append((name, team))
                return

        # Handle dictionaries grouped under team names.
        for key, value in node.items():
            if isinstance(value, (dict, list)):
                next_team = inherited_team
                key_text = str(key).strip()
                if key_text and key_text.casefold() not in {
                    "players", "lineup", "on_floor", "onfloor"
                }:
                    # Use the key as a team only for grouped structures.
                    if isinstance(value, list) and value:
                        first = value[0]
                        if isinstance(first, dict) and get_key(first, NAME_KEYS):
                            next_team = key_text
                walk(value, next_team)

    walk(data)

    # Keep only unique player/team pairs.
    unique = {}
    for name, team in observations:
        unique[(norm(name), norm(team))] = (name, team)

    return list(unique.values())



def make_lineup(snapshot_value):
    """
    Parse the documented on_floor structure:
    [{"id": ..., "name": ..., "team": ...}, ...]
    Only accept exactly 10 unique players split 5-and-5.
    """
    data = parse_json(snapshot_value)

    if not isinstance(data, list) or len(data) != 10:
        return None

    by_player = {}

    for item in data:
        if not isinstance(item, dict):
            return None

        player_id = item.get("id")
        name = str(item.get("name") or "").strip()
        team = str(item.get("team") or "").strip()

        if not name or not team:
            return None

        # Prefer stable player IDs when available.
        key = f"id:{player_id}" if player_id is not None else f"name:{norm(name)}"

        if key in by_player:
            return None

        by_player[key] = {
            "id": player_id,
            "name": name,
            "team": team,
            "team_key": norm(team),
        }

    team_counts = Counter(p["team_key"] for p in by_player.values())

    if len(by_player) != 10:
        return None

    if len(team_counts) != 2 or sorted(team_counts.values()) != [5, 5]:
        return None

    return by_player


def lineup_signature(lineup):
    if lineup is None:
        return None

    return tuple(sorted(
        (norm(value["name"]), value["team_key"])
        for value in lineup.values()
    ))


def build_fallback_lineup(game_frame):
    """Build an imputed 5-on-5 lineup from the most observed game players."""
    appearances = Counter()
    players = {}

    for snapshot, row_count in game_frame["on_floor"].dropna().value_counts().items():
        data = parse_json(snapshot)
        if not isinstance(data, list):
            continue

        seen = set()
        for item in data:
            if not isinstance(item, dict):
                continue

            player_id = item.get("id")
            name = str(item.get("name") or "").strip()
            team = str(item.get("team") or "").strip()
            if not name or not team:
                continue

            key = f"id:{player_id}" if player_id is not None else f"name:{norm(name)}"
            if key in seen:
                continue
            seen.add(key)
            appearances[key] += int(row_count)
            players[key] = {
                "id": player_id,
                "name": name,
                "team": team,
                "team_key": norm(team),
            }

    teams = defaultdict(list)
    for key, player in players.items():
        teams[player["team_key"]].append((key, player))

    if len(teams) != 2 or any(len(roster) < 5 for roster in teams.values()):
        return None

    lineup = {}
    for roster in teams.values():
        roster.sort(key=lambda item: (-appearances[item[0]], norm(item[1]["name"])))
        for key, player in roster[:5]:
            lineup[key] = dict(player)

    return lineup



# ------------------------------------------------------------
# Substitution parser
# ------------------------------------------------------------

def parse_substitution(text):
    """
    Parse common event text:
      'Player Name subbing in for Team Name'
      'Player Name subbing out for Team Name'

    Returns (player_name, direction, team_name) or None.
    """
    if not isinstance(text, str):
        return None

    text = re.sub(r"\s+", " ", text).strip()

    pattern = re.compile(
        r"^(.*?)\s+subbing\s+(in|out)\s+for\s+(.+?)\s*$",
        re.IGNORECASE
    )
    match = pattern.search(text)

    if not match:
        return None

    player = match.group(1).strip(" .,:;")
    direction = match.group(2).casefold()
    team = match.group(3).strip(" .,:;")

    if not player or not team:
        return None

    return player, direction, team


def build_substitution_groups(game_period_df):
    """
    Return substitution events grouped by clock timestamp.

    The clock is in seconds remaining, so events are processed from
    higher to lower secondsRemaining.
    """
    groups = defaultdict(list)

    candidate_rows = game_period_df[
        game_period_df["playText"].astype("string").str.contains(
            "subbing", case=False, na=False
        )
    ]

    for _, row in candidate_rows.iterrows():
        parsed = parse_substitution(row.get("playText"))
        if parsed is None:
            continue

        try:
            clock = float(row["secondsRemaining"])
        except (TypeError, ValueError):
            continue

        player, direction, team = parsed
        groups[clock].append({
            "player": player,
            "player_key": norm(player),
            "direction": direction,
            "team": team,
            "team_key": norm(team),
        })

    return groups


# ------------------------------------------------------------
# Apply a substitution group
# ------------------------------------------------------------


def apply_substitution_group(lineup, events):
    """
    Apply substitutions using snapshot player IDs where available.
    Existing lineup players are matched by normalized name because
    substitution text supplies names rather than IDs.
    """
    current = {key: dict(value) for key, value in lineup.items()}

    def find_player_key(player_name):
        target = norm(player_name)
        matches = [
            key for key, player in current.items()
            if norm(player["name"]) == target
        ]
        return matches[0] if len(matches) == 1 else None

    outs = [e for e in events if e["direction"] == "out"]
    ins = [e for e in events if e["direction"] == "in"]

    # Cancel duplicate same-timestamp in/out references for the same name.
    out_counts = Counter(e["player_key"] for e in outs)
    in_counts = Counter(e["player_key"] for e in ins)

    for player_name in set(out_counts) & set(in_counts):
        cancel = min(out_counts[player_name], in_counts[player_name])
        out_counts[player_name] -= cancel
        in_counts[player_name] -= cancel

    outs = [
        e for e in outs
        for _ in range(out_counts[e["player_key"]])
    ]
    ins = [
        e for e in ins
        for _ in range(in_counts[e["player_key"]])
    ]

    # Remove outgoing players.
    for event in outs:
        key = find_player_key(event["player"])

        if key is None:
            return lineup, False, (
                f"Outgoing player not uniquely identified: {event['player']}"
            )

        actual_team = current[key]["team_key"]
        if event["team_key"] and actual_team != event["team_key"]:
            return lineup, False, (
                f"Team mismatch for outgoing player: {event['player']}"
            )

        del current[key]

    # Add incoming players. Use a name key until a game-wide ID map
    # is available; future snapshots can still validate by name/team.
    for event in ins:
        if find_player_key(event["player"]) is not None:
            return lineup, False, (
                f"Incoming player already in lineup: {event['player']}"
            )

        team_key = event["team_key"]
        team_labels = {
            p["team_key"]: p["team"]
            for p in lineup.values()
        }

        if team_key not in team_labels:
            return lineup, False, (
                f"Incoming player's team not identified: {event['team']}"
            )

        key = f"name:{event['player_key']}"
        if key in current:
            return lineup, False, (
                f"Duplicate incoming player: {event['player']}"
            )

        current[key] = {
            "id": None,
            "name": event["player"],
            "team": team_labels[team_key],
            "team_key": team_key,
        }

    counts = Counter(p["team_key"] for p in current.values())

    if len(current) != 10 or len(counts) != 2 or sorted(counts.values()) != [5, 5]:
        return lineup, False, (
            "Substitution group did not produce a valid 5-on-5 lineup"
        )

    return current, True, ""



# ------------------------------------------------------------
# Snapshot selection
# ------------------------------------------------------------

def collect_snapshots(game_period_df):
    """
    For each clock second, select the most frequent complete lineup.
    A tied modal lineup is treated as ambiguous and excluded.
    """
    signatures_by_clock = defaultdict(Counter)
    lineups_by_clock = defaultdict(dict)

    snapshot_counts = game_period_df.groupby(
        ["secondsRemaining", "on_floor"], dropna=False
    ).size()

    for (clock, snapshot), count in snapshot_counts.items():
        try:
            clock = float(clock)
        except (TypeError, ValueError):
            continue

        lineup = make_lineup(snapshot)
        if lineup is not None:
            signature = lineup_signature(lineup)
            signatures_by_clock[clock][signature] += int(count)
            lineups_by_clock[clock].setdefault(signature, lineup)

    selected = {}
    ambiguous = set()

    for clock, signatures in signatures_by_clock.items():
        top_count = max(signatures.values())
        top_signatures = [
            sig for sig, count in signatures.items()
            if count == top_count
        ]

        if len(top_signatures) != 1:
            ambiguous.add(clock)
            continue

        winning_signature = top_signatures[0]
        selected[clock] = lineups_by_clock[clock][winning_signature]

    # Descending clock = chronological order from earlier to later.
    return selected, ambiguous


# ------------------------------------------------------------
# Reconstruct one game-period
# ------------------------------------------------------------

def reconstruct_period(game_id, period, frame, game_frame=None):
    length = period_length(period)
    snapshots, ambiguous_times = collect_snapshots(frame)
    substitution_groups = build_substitution_groups(frame)

    times = sorted(snapshots.keys(), reverse=True)

    interval_rows = []
    gap_results = []

    def add_interval(start, end, lineup, confidence, interval_status):
        seconds = start - end
        if seconds <= 0:
            return

        for player_key, player in lineup.items():
            interval_rows.append({
                "game_id": game_id,
                "period": period,
                "start_seconds_remaining": start,
                "end_seconds_remaining": end,
                "seconds": seconds,
                "player": player["name"],
                "player_key": player_key,
                "team": player["team"],
                "confidence": confidence,
                "interval_status": interval_status,
            })

    if not times:
        fallback = build_fallback_lineup(game_frame) if game_frame is not None else None
        if fallback is not None:
            add_interval(length, 0, fallback, "LOW", "IMPUTED")
            gap_results.append({
                "game_id": game_id,
                "period": period,
                "start_clock": length,
                "end_clock": 0,
                "seconds": length,
                "status": "IMPUTED",
                "confidence": "LOW",
                "error": "No complete snapshots; used the five most observed players per team in this game",
            })
        else:
            gap_results.append({
                "game_id": game_id,
                "period": period,
                "start_clock": length,
                "end_clock": 0,
                "seconds": length,
                "status": "UNRESOLVED",
                "confidence": "NONE",
                "error": "No complete snapshots or valid game-level fallback lineup",
            })

    for start_clock, end_clock in zip(times, times[1:]):
        elapsed = start_clock - end_clock
        if elapsed <= 0:
            continue

        start_lineup = snapshots[start_clock]
        expected_end = snapshots[end_clock]

        # Only events strictly inside the two snapshot timestamps
        # are applied. Endpoint semantics can be ambiguous.
        events_between = [
            clock for clock in substitution_groups
            if end_clock < clock < start_clock
        ]
        events_between.sort(reverse=True)

        working = {
            key: dict(value)
            for key, value in start_lineup.items()
        }

        cursor = start_clock
        candidate_intervals = []
        valid = True
        error = ""

        for event_clock in events_between:
            # The current lineup applies until this substitution time.
            if cursor > event_clock:
                candidate_intervals.append({
                    "start": cursor,
                    "end": event_clock,
                    "lineup": {
                        key: dict(value) for key, value in working.items()
                    },
                })

            updated, success, reason = apply_substitution_group(
                working, substitution_groups[event_clock]
            )

            if not success:
                valid = False
                error = f"At {event_clock}: {reason}"
                break

            working = updated
            cursor = event_clock

        if valid and cursor > end_clock:
            candidate_intervals.append({
                "start": cursor,
                "end": end_clock,
                "lineup": {
                    key: dict(value) for key, value in working.items()
                },
            })

        if valid:
            if lineup_signature(working) != lineup_signature(expected_end):
                valid = False
                error = "Applied substitutions did not match the next observed lineup"

        if valid:
            has_events = bool(events_between)
            confidence = (
                "MEDIUM" if has_events else
                ("HIGH" if elapsed <= MAX_NO_SUB_GAP else "LOW")
            )

            # Long gaps without substitutions are not accepted as high
            # confidence. We retain them only as LOW-confidence intervals
            # if the endpoint lineups agree.
            if not has_events and elapsed > MAX_NO_SUB_GAP:
                valid = False
                error = "Gap too long without substitution evidence"

        if valid:
            for interval in candidate_intervals:
                add_interval(
                    interval["start"], interval["end"], interval["lineup"],
                    confidence, "ASSIGNED"
                )

            gap_results.append({
                "game_id": game_id,
                "period": period,
                "start_clock": start_clock,
                "end_clock": end_clock,
                "seconds": elapsed,
                "status": "ACCEPTED",
                "confidence": confidence,
                "error": "",
            })
        else:
            if lineup_signature(start_lineup) == lineup_signature(expected_end):
                imputed_intervals = [(start_clock, end_clock, start_lineup)]
            else:
                midpoint = (start_clock + end_clock) / 2
                imputed_intervals = [
                    (start_clock, midpoint, start_lineup),
                    (midpoint, end_clock, expected_end),
                ]

            for interval_start, interval_end, lineup in imputed_intervals:
                add_interval(interval_start, interval_end, lineup, "LOW", "IMPUTED")

            gap_results.append({
                "game_id": game_id,
                "period": period,
                "start_clock": start_clock,
                "end_clock": end_clock,
                "seconds": elapsed,
                "status": "IMPUTED",
                "confidence": "LOW",
                "error": error,
            })

    edge_seconds_imputed = 0
    if times:
        start_edge = max(0, length - times[0])
        end_edge = max(0, times[-1])
        if start_edge:
            add_interval(length, times[0], snapshots[times[0]], "LOW", "IMPUTED")
            edge_seconds_imputed += start_edge
        if end_edge:
            add_interval(times[-1], 0, snapshots[times[-1]], "LOW", "IMPUTED")
            edge_seconds_imputed += end_edge

    intervals = pd.DataFrame(interval_rows)
    gaps = pd.DataFrame(gap_results)

    confirmed_seconds = (
        int(gaps.loc[gaps["status"] == "ACCEPTED", "seconds"].sum())
        if not gaps.empty else 0
    )
    imputed_between_snapshots = (
        int(gaps.loc[gaps["status"] == "IMPUTED", "seconds"].sum())
        if not gaps.empty else 0
    )
    unresolved_seconds = (
        int(gaps.loc[gaps["status"] == "UNRESOLVED", "seconds"].sum())
        if not gaps.empty else 0
    )
    imputed_seconds = min(length, imputed_between_snapshots + edge_seconds_imputed)

    accepted_gaps = (
        int((gaps["status"] == "ACCEPTED").sum())
        if not gaps.empty else 0
    )
    imputed_gaps = (
        int((gaps["status"] == "IMPUTED").sum())
        if not gaps.empty else 0
    )
    unresolved_gaps = (
        int((gaps["status"] == "UNRESOLVED").sum())
        if not gaps.empty else 0
    )

    quality = {
        "game_id": game_id,
        "period": period,
        "period_length_seconds": length,
        "valid_snapshot_times": len(times),
        "ambiguous_snapshot_times": len(ambiguous_times),
        "candidate_gaps": max(0, len(times) - 1),
        "accepted_gaps": accepted_gaps,
        "imputed_gaps": imputed_gaps,
        "unresolved_gaps": unresolved_gaps,
        "seconds_confirmed": confirmed_seconds,
        "seconds_imputed": imputed_seconds,
        "seconds_assigned": confirmed_seconds + imputed_seconds,
        "seconds_uncertain_between_snapshots": imputed_between_snapshots,
        "edge_seconds_imputed": edge_seconds_imputed,
        "edge_seconds_not_reconstructed": unresolved_seconds,
        "seconds_uncertain_estimate": imputed_seconds + unresolved_seconds,
        "status": (
            "UNRESOLVED" if unresolved_gaps else
            "IMPUTED" if imputed_gaps or edge_seconds_imputed else
            "PASS"
        ),
    }

    return intervals, gaps, quality


# ------------------------------------------------------------
# Main
# ------------------------------------------------------------

def main():
    if not INPUT_FILE.exists():
        raise FileNotFoundError(f"Input file not found: {INPUT_FILE}")

    df = pd.read_csv(INPUT_FILE, low_memory=False)

    required = {"sourceId", "period", "secondsRemaining", "playText", "on_floor"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Input file is missing required columns: {sorted(missing)}")

    df["game_id"] = df["sourceId"].astype(str).str[:9]
    df["period"] = pd.to_numeric(df["period"], errors="coerce")
    df["secondsRemaining"] = pd.to_numeric(
        df["secondsRemaining"], errors="coerce"
    )

    df = df.dropna(subset=["game_id", "period", "secondsRemaining"]).copy()
    df["period"] = df["period"].astype(int)

    all_intervals = []
    all_gaps = []
    all_quality = []

    groups = df.groupby(["game_id", "period"], sort=False)
    game_frames = {
        game_id: game_frame
        for game_id, game_frame in df.groupby("game_id", sort=False)
    }

    for (game_id, period), frame in groups:
        intervals, gaps, quality = reconstruct_period(
            game_id, period, frame, game_frames[game_id]
        )

        if not intervals.empty:
            all_intervals.append(intervals)

        if not gaps.empty:
            all_gaps.append(gaps)

        all_quality.append(quality)

    intervals_df = (
        pd.concat(all_intervals, ignore_index=True)
        if all_intervals else pd.DataFrame()
    )
    gaps_df = (
        pd.concat(all_gaps, ignore_index=True)
        if all_gaps else pd.DataFrame()
    )
    quality_df = pd.DataFrame(all_quality)

    # Player minutes by game.
    if intervals_df.empty:
        game_minutes = pd.DataFrame(columns=[
            "game_id", "player", "team", "seconds", "minutes"
        ])
        period_minutes = pd.DataFrame(columns=[
            "game_id", "period", "player", "team", "seconds", "minutes"
        ])
    else:
        period_minutes = (
            intervals_df.groupby(
                ["game_id", "period", "player_key", "player", "team"],
                as_index=False
            )["seconds"].sum()
        )
        period_minutes["minutes"] = period_minutes["seconds"] / 60

        game_minutes = (
            period_minutes.groupby(
                ["game_id", "player_key", "player", "team"],
                as_index=False
            )["seconds"].sum()
        )
        game_minutes["minutes"] = game_minutes["seconds"] / 60

        period_minutes = period_minutes.drop(columns=["player_key"])
        game_minutes = game_minutes.drop(columns=["player_key"])

    # Save all outputs without touching V1.
    game_minutes.to_csv(OUTPUT_GAME, index=False)
    period_minutes.to_csv(OUTPUT_PERIOD, index=False)
    quality_df.to_csv(OUTPUT_QUALITY, index=False)
    intervals_df.to_csv(OUTPUT_INTERVALS, index=False)

    print("\nV2 reconstruction complete.")
    print(f"Game minutes:   {OUTPUT_GAME}")
    print(f"Period minutes: {OUTPUT_PERIOD}")
    print(f"Quality report: {OUTPUT_QUALITY}")
    print(f"Intervals:      {OUTPUT_INTERVALS}")

    print("\nQuality summary:")
    if not quality_df.empty:
        print(quality_df["status"].value_counts().to_string())
        print(
            "\nTotal seconds assigned:",
            int(quality_df["seconds_assigned"].sum())
        )
        print(
            "Estimated/imputed seconds:",
            int(quality_df["seconds_uncertain_estimate"].sum())
        )

    if not gaps_df.empty:
        print("\nGap summary:")
        print(gaps_df["status"].value_counts().to_string())


if __name__ == "__main__":
    main()
