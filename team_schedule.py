"""Serve full schedules and completed-game stats for Agrest Analytics."""

import csv
import json
import math
import random
import sqlite3
import unicodedata
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from project_matchups import SIMULATIONS_PER_MATCHUP, load_ratings, summarize_matchup


router = APIRouter()
ROOT = Path(__file__).resolve().parent
CURRENT_SEASON = 2027
COLUMNS = {"team", "contest_id", "game_date", "full_points", "full_possessions"}
SITE_CODES = {"home": "H", "h": "H", "away": "A", "a": "A", "neutral": "N", "n": "N", "neutral site": "N"}
PROJECTION_SITES = {"H": "home", "A": "away", "N": "neutral"}
TIER_LIMITS = {"H": (30, 75, 160), "N": (50, 100, 200), "A": (75, 135, 240)}
SCHEDULE_NAMES = {
    "Alcorn": "Alcorn St.",
    "Alcorn State": "Alcorn St.",
    "Alcorn State University": "Alcorn St.",
    "American University": "American",
    "Ark.-Pine Bluff": "Arkansas-Pine Bluff",
    "Army West Point": "Army",
    "Boston U.": "Boston University",
    "Cal State Bakersfield": "CSU Bakersfield",
    "Cal State Fullerton": "Cal St. Fullerton",
    "Cal State Northridge": "CSUN",
    "Central Connecticut State": "Central Conn. St.",
    "Eastern Illinois": "Eastern Ill.",
    "East Tennessee State": "ETSU",
    "Fairleigh Dickinson": "FDU",
    "Florida Atlantic": "Fla. Atlantic",
    "Florida Gulf Coast": "FGCU",
    "Florida International": "FIU",
    "Incarnate Word": "UIW",
    "University of the Incarnate Word": "UIW",
    "Long Island University": "LIU",
    "Maryland Eastern Shore": "UMES",
    "Miami": "Miami (FL)",
    "Mississippi Valley State": "Mississippi Val.",
    "North Carolina A&T": "N.C. A&T",
    "North Carolina Central": "N.C. Central",
    "North Carolina State": "NC State",
    "NIU": "Northern Illinois",
    "Pennsylvania": "Penn",
    "Queens University": "Queens (NC)",
    "South Carolina Upstate": "USC Upstate",
    "Southern California": "USC",
    "Southeast Missouri State": "Southeast Mo. St.",
    "St. John's (NY)": "St. John's",
    "St. Thomas-Minnesota": "St. Thomas (MN)",
    "Texas A&M-Corpus Christi": "A&M-Corpus Christi",
    "UT Rio Grande Valley": "UTRGV",
    "Western Kentucky": "Western Ky.",
}
ROSTER_ABBREVIATIONS = {
    "ala.": "alabama", "ariz.": "arizona", "ark.": "arkansas",
    "caro.": "carolina", "colo.": "colorado", "conn.": "connecticut",
    "fla.": "florida", "ga.": "georgia", "ill.": "illinois",
    "ind.": "indiana", "ky.": "kentucky", "la.": "louisiana",
    "mich.": "michigan", "miss.": "mississippi", "mo.": "missouri",
    "tenn.": "tennessee", "val.": "valley", "wash.": "washington",
}


def team_key(name):
    text = unicodedata.normalize("NFKC", name or "").casefold()
    words = text.replace(".", "").replace("’", "'").split()
    if len(words) > 1 and words[-1] == "st":
        words[-1] = "state"
    return " ".join(words)


def aliases_for(season):
    path = ROOT / f"d1_teams_{season}.csv"
    aliases = {team_key(source): team for source, team in SCHEDULE_NAMES.items()}
    if not path.is_file():
        return aliases
    expanded = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            team = (row.get("team") or "").strip()
            for name in (team, row.get("source_team")):
                if team and team_key(name):
                    aliases[team_key(name)] = SCHEDULE_NAMES.get(team, team)
            long_name = " ".join(
                ROSTER_ABBREVIATIONS.get(word.casefold(), word) for word in team.split()
            )
            if long_name != team:
                expanded.setdefault(team_key(long_name), set()).add(team)
    for key, candidates in expanded.items():
        if len(candidates) == 1:
            aliases.setdefault(key, next(iter(candidates)))
    return aliases


def game_date(text):
    text = (text or "").strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return date.fromisoformat(text[:10])
    return datetime.strptime(text, "%m/%d/%Y").date()


def numeric(text):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def site_code(location):
    return SITE_CODES.get((location or "").strip().casefold())


def opponent_ranks(path, aliases, names=None):
    if not path.is_file():
        return {}
    ratings = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            key = team_key(row.get("team"))
            try:
                efficiency = float(row.get("competitive_adj_net_eff") or "")
            except ValueError:
                continue
            if key and math.isfinite(efficiency):
                name = aliases.get(key, row["team"].strip())
                canonical_key = team_key(name)
                ratings[canonical_key] = efficiency
                if names is not None:
                    names[row["team"].strip()] = name
    ranks = {}
    previous = None
    for position, (key, efficiency) in enumerate(
        sorted(ratings.items(), key=lambda item: item[1], reverse=True), start=1
    ):
        if efficiency != previous:
            rank = position
            previous = efficiency
        ranks[key] = rank
    return ranks


def matchup_tier(rank, site):
    if rank is None or site not in TIER_LIMITS:
        return None
    return 1 + sum(rank > cutoff for cutoff in TIER_LIMITS[site])


def score_fields(scored, allowed):
    scored, allowed = numeric(scored), numeric(allowed)
    if (
        scored is None or allowed is None or scored == allowed
        or not scored.is_integer() or not allowed.is_integer()
    ):
        return None, None
    return ("W" if scored > allowed else "L"), f"{int(scored)}–{int(allowed)}"


def read_completed_games(path, team, aliases, today):
    def canonical(name):
        return aliases.get(team_key(name), (name or "").strip())

    target = team_key(canonical(team)) if team is not None else None
    contests = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = COLUMNS - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"Missing schedule source columns: {', '.join(sorted(missing))}.")
        for row in reader:
            contests.setdefault(row["contest_id"], []).append(row)

    games = {}
    for contest_id, rows in contests.items():
        if len(rows) != 2:
            continue
        for own, other in (rows, rows[::-1]):
            key = team_key(canonical(own["team"]))
            if not key or (target is not None and key != target):
                continue
            opponent = canonical(other["team"])
            if not opponent or team_key(opponent) == key:
                continue
            played = game_date(own["game_date"])
            if played > today:
                continue
            result, score = score_fields(own["full_points"], other["full_points"])
            if result is None:
                continue

            scored, allowed = float(own["full_points"]), float(other["full_points"])
            own_poss = numeric(own["full_possessions"])
            opp_poss = numeric(other["full_possessions"])
            games.setdefault(key, []).append({
                "contest_id": contest_id,
                "date": played.isoformat(),
                "site": site_code(own.get("venue") or own.get("location")),
                "opponent": opponent,
                "result": result,
                "score": score,
                "offensive_efficiency": round(100 * scored / own_poss, 2) if own_poss else None,
                "defensive_efficiency": round(100 * allowed / opp_poss, 2) if opp_poss else None,
                "possessions": round((own_poss + opp_poss) / 2, 2) if own_poss and opp_poss else None,
            })

    return games if target is None else games.get(target, [])


def read_scheduled_games(path, season, team, aliases):
    def canonical(name):
        return aliases.get(team_key(name), (name or "").strip())

    target = team_key(canonical(team)) if team is not None else None
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        columns = {row["name"].casefold(): row["name"] for row in conn.execute("PRAGMA table_info(team_schedules)")}
        conference_column = columns.get("conference_game") or columns.get("conferencegame")
        # These names are selected from a fixed set of known schedule columns.
        conference_sql = f'"{conference_column}"' if conference_column else "NULL"
        gametype_sql = "gametype" if "gametype" in columns else "NULL"
        tournament_sql = "tournament" if "tournament" in columns else "NULL"
        rows = conn.execute(
            f"""
            SELECT game_id, date, team, opponent, completed, team_score, opponent_score, location,
                   {conference_sql} AS conference_game, {gametype_sql} AS gametype,
                   {tournament_sql} AS tournament
            FROM team_schedules
            WHERE season = ?
            """,
            (season,),
        )
        games = {}
        for row in rows:
            key = team_key(canonical(row["team"]))
            if not key or (target is not None and key != target):
                continue
            result, score = None, None
            if row["completed"] == 1:
                result, score = score_fields(row["team_score"], row["opponent_score"])
            games.setdefault(key, []).append({
                "contest_id": None,
                "schedule_game_id": row["game_id"],
                "date": game_date(row["date"]).isoformat(),
                "site": site_code(row["location"]),
                "opponent": canonical(row["opponent"]),
                "conference_game": row["conference_game"],
                "gametype": row["gametype"],
                "tournament": row["tournament"],
                "result": result,
                "score": score,
                "offensive_efficiency": None,
                "defensive_efficiency": None,
                "possessions": None,
            })
    return games if target is None else games.get(target, [])


def merge_game_stats(game, stats):
    sites = (stats.get("site"), game.get("site"))
    site = "N" if "N" in sites else sites[0] or sites[1]
    return {**game, **stats, "date": game["date"], "site": site}


def make_schedule(completed, scheduled, aliases=None):
    # The feeds use different game IDs. Match by opponent and date, using
    # the score to distinguish completed games and handle timezone differences.
    remaining = completed.copy()
    games = []
    scheduled.sort(key=lambda row: row["result"] is None)
    for game in scheduled:
        same_opponent = [
            row for row in remaining if team_key(row["opponent"]) == team_key(game["opponent"])
        ]
        same_day = [row for row in same_opponent if row["date"] == game["date"]]
        matches = [row for row in same_day if row["score"] == game["score"]]
        if not matches and len(same_day) == 1:
            matches = same_day
        if not matches and game["score"] is not None:
            day = date.fromisoformat(game["date"])
            matches = [
                row for row in same_opponent if row["score"] == game["score"]
                and abs((date.fromisoformat(row["date"]) - day).days) <= 1
            ]
        if len(matches) == 1:
            match = matches[0]
            remaining.remove(match)
            game = merge_game_stats(game, match)
        games.append(game)
    # Match previously unseen name variants only when the date and final
    # score identify one game in each feed for the selected team.
    known_names = set((aliases or {}).values())
    for index, game in enumerate(games):
        if game["contest_id"] or game["score"] is None or game["opponent"] in known_names:
            continue
        fingerprint = (game["date"], game["score"])
        matches = [row for row in completed if (row["date"], row["score"]) == fingerprint]
        schedule_count = sum((row["date"], row["score"]) == fingerprint for row in scheduled)
        if len(matches) == 1 and schedule_count == 1 and matches[0] in remaining:
            match = matches[0]
            remaining.remove(match)
            games[index] = merge_game_stats(game, match)
    games.extend(remaining)

    games.sort(key=lambda row: (row["date"], str(row["contest_id"] or row.get("schedule_game_id") or "").zfill(20)))
    wins = losses = 0
    for game in games:
        wins += game["result"] == "W"
        losses += game["result"] == "L"
        game["record"] = f"{wins}-{losses}" if game["result"] else None
    return games


def add_schedule_projections(games, path, team, aliases, today):
    upcoming = [
        game for game in games
        if game["result"] is None and game["date"] >= today.isoformat()
    ]
    if not upcoming:
        return
    try:
        ratings, league_efficiency, league_pace = load_ratings(path)
    except (OSError, ValueError):
        return
    by_team = {}
    for rating in ratings.values():
        key = team_key(rating.name)
        canonical = team_key(aliases.get(key, rating.name))
        by_team[canonical] = rating
    own = by_team.get(team_key(team))
    if own is None:
        return
    for game in upcoming:
        opponent = by_team.get(team_key(game["opponent"]))
        if opponent is None or opponent == own:
            continue
        # Use the same ordering and seed when viewed from either team page.
        first, second = sorted((own, opponent), key=lambda rating: rating.name)
        own_first = own == first
        site = game["site"]
        if not own_first:
            site = {"H": "A", "A": "H"}.get(site, site)
        first_site = PROJECTION_SITES.get(site, "neutral")
        seed = f"{first.name}|{second.name}|{first_site}"
        first_wins, winner_score, runner_up_score, first_win_count = summarize_matchup(
            first, second, league_efficiency, league_pace, first_site, random.Random(seed)
        )
        wins = first_win_count if own_first else SIMULATIONS_PER_MATCHUP - first_win_count
        game["projection"] = {
            "result": "W" if first_wins == own_first else "L",
            "score": f"{winner_score}–{runner_up_score}",
            "win_probability": wins / SIMULATIONS_PER_MATCHUP,
            "team": own.name,
            "opponent": opponent.name,
        }


def read_conferences(paths, aliases):
    conferences = {}
    for path in paths:
        if not path.is_file():
            continue
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                key = team_key(row.get("team"))
                conference = (row.get("conference") or "").strip().casefold()
                if key and conference:
                    conferences.setdefault(team_key(aliases.get(key, key)), conference)
    return conferences


def projected_records(games, team, conferences):
    """Find the modal overall record and its most likely conference split."""
    all_probabilities = []
    conference_probabilities = []
    other_probabilities = []
    own_conference = conferences.get(team_key(team))
    explicit_conference_flags = True
    for game in games:
        projection = game.get("projection", {})
        probability = {"W": 1.0, "L": 0.0}.get(game["result"], projection.get("win_probability"))
        all_probabilities.append(probability)
        gametype = "".join(c for c in str(game.get("gametype") or "").casefold() if c.isalnum())
        tournament = str(game.get("tournament") or "").strip().casefold()
        flag = str(game.get("conference_game")).strip().casefold()
        postseason = gametype in {"postseason", "conferencetournament", "ncaatournament"}
        if postseason or tournament not in {"", "0", "false", "none"}:
            conference_game = False
        elif flag in {"1", "true", "0", "false"}:
            conference_game = flag in {"1", "true"}
        else:
            explicit_conference_flags = False
            opponent_conference = conferences.get(team_key(game["opponent"]))
            conference_game = bool(own_conference and own_conference == opponent_conference)
        (conference_probabilities if conference_game else other_probabilities).append(probability)

    def distribution(probabilities):
        chances = [1.0]
        for probability in probabilities:
            if probability is None:
                return None
            losses = [value * (1 - probability) for value in chances] + [0.0]
            wins = [0.0] + [value * probability for value in chances]
            chances = [loss + win for loss, win in zip(losses, wins)]
        return chances

    def record(wins, games_played):
        return f"{wins}–{games_played - wins}"

    overall = distribution(all_probabilities)
    overall_wins = max(range(len(overall)), key=overall.__getitem__) if overall else None
    overall_record = record(overall_wins, len(games)) if overall_wins is not None else None
    conference_record = None
    if own_conference or explicit_conference_flags:
        conference = distribution(conference_probabilities)
        if conference:
            if overall_wins is not None:
                other = distribution(other_probabilities)
                conference = [
                    chance * other[overall_wins - wins]
                    if 0 <= overall_wins - wins < len(other) else 0.0
                    for wins, chance in enumerate(conference)
                ]
            conference_wins = max(range(len(conference)), key=conference.__getitem__)
            conference_record = record(conference_wins, len(conference_probabilities))
    return {"overall": overall_record, "conference": conference_record}


@router.get("/api/core/team-schedule", response_model=None)
def team_schedule(response: Response, team: str = Query(min_length=1), season: int = Query(default=CURRENT_SEASON, ge=2000, le=2100)):
    path = ROOT / "sportsdataverse_pbp" / "mbb" / str(season) / "team_game_stats.csv"
    database = ROOT / "app" / "schedules.db"
    has_stats, has_database = path.is_file(), database.is_file()
    if not has_stats and not has_database:
        raise HTTPException(status_code=404, detail="Schedule data is unavailable for this season.")
    try:
        aliases = aliases_for(season)
        today = datetime.now(timezone.utc).date()
        display_team = aliases.get(team_key(team), team)
        completed = read_completed_games(path, team, aliases, today) if has_stats else []
        scheduled = read_scheduled_games(database, season, team, aliases) if has_database else []
        games = make_schedule(completed, scheduled, aliases)
        ranks = opponent_ranks(path.with_name("team_season_stats.csv"), aliases)
        for game in games:
            game["opponent_rank"] = ranks.get(team_key(game["opponent"]))
            game["tier"] = matchup_tier(game["opponent_rank"], game["site"])
        add_schedule_projections(games, path.with_name("team_season_stats.csv"), display_team, aliases, today)
        records = None
        if scheduled:
            conference_sources = (ROOT / f"d1_teams_{season}.csv", path.with_name("team_season_stats.csv"))
            conferences = read_conferences(conference_sources, aliases)
            records = projected_records(games, display_team, conferences)
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise HTTPException(status_code=503, detail=f"Schedule data could not be read: {exc}") from exc
    response.headers["Cache-Control"] = "no-store"
    return {"team": display_team, "season": season, "games": games, "has_schedule": bool(scheduled),
            "projected_record": records}


@router.get("/api/core/tier-records", response_model=None)
def tier_records(response: Response, season: int = Query(default=CURRENT_SEASON, ge=2000, le=2100)):
    season_dir = ROOT / "sportsdataverse_pbp" / "mbb" / str(season)
    stats = season_dir / "team_game_stats.csv"
    database = ROOT / "app" / "schedules.db"
    records = {}
    d1_records = {}
    try:
        aliases = aliases_for(season)
        names = {}
        ranks = opponent_ranks(season_dir / "team_season_stats.csv", aliases, names)
        display_names = {team_key(name): name for name in names.values()}
        d1_teams = set(display_names) | {team_key(name) for name in aliases.values()}
        completed = (
            read_completed_games(stats, None, aliases, datetime.now(timezone.utc).date())
            if stats.is_file() else {}
        )
        scheduled = read_scheduled_games(database, season, None, aliases) if database.is_file() else {}
        for team in ranks:
            if team not in completed and team not in scheduled:
                continue
            games = make_schedule(completed.get(team, []), scheduled.get(team, []), aliases)
            counts = [[0, 0] for _ in range(4)]
            wins = losses = 0
            for game in games:
                if team_key(game["opponent"]) in d1_teams:
                    wins += game["result"] == "W"
                    losses += game["result"] == "L"
            d1_records[display_names[team]] = f"{wins}-{losses}"
            for game in games:
                tier = matchup_tier(ranks.get(team_key(game["opponent"])), game["site"])
                if tier is not None and game["result"] in ("W", "L"):
                    counts[tier - 1][int(game["result"] == "L")] += 1
            records[display_names[team]] = [f"{wins}-{losses}" for wins, losses in counts]
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise HTTPException(status_code=503, detail=f"Tier records could not be read: {exc}") from exc
    response.headers["Cache-Control"] = "no-store"
    return {"season": season, "records": records, "d1_records": d1_records, "team_names": names}


SCHEDULE_JS = r'''
(() => {
  const match = /^\/team\/([^/]+)\/?$/.exec(window.location.pathname);
  if (!match) return;

  const team = decodeURIComponent(match[1]);
  const season = new URLSearchParams(window.location.search).get("season");
  const params = new URLSearchParams({ team });
  if (season) params.set("season", season);

  const panel = document.getElementById("core-team-schedule") ?? document.createElement("section");
  panel.id = "core-team-schedule";
  panel.setAttribute("aria-labelledby", "core-schedule-heading");
  if (!panel.isConnected) (document.querySelector("main") ?? document.body).append(panel);

  const style = document.createElement("style");
  style.textContent = `
    #core-team-schedule { margin: 2rem 0; }
    #core-team-schedule .schedule-scroll { overflow-x: auto; }
    #core-team-schedule table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
    #core-team-schedule th, #core-team-schedule td {
      padding: .65rem .8rem; border-bottom: 1px solid #dce4ea; text-align: right; white-space: nowrap;
    }
    #core-team-schedule :is(th, td):is(:first-child, :nth-child(3)) { text-align: left; }
    #core-team-schedule :is(th, td):nth-child(2) { text-align: center; }
    #core-team-schedule thead { background: #15314b; color: white; }
    #core-team-schedule .schedule-win { color: #146140; font-weight: 700; }
    #core-team-schedule .schedule-loss { color: #9f2929; font-weight: 700; }
    #core-team-schedule .schedule-upcoming { color: #4b6073; }
    #core-team-schedule .schedule-upcoming a { color: #154e83; text-underline-offset: .15em; }
    #core-team-schedule tfoot { background: #eef3f8; font-weight: 700; }
  `;
  document.head.append(style);

  function element(tag, text) {
    const result = document.createElement(tag);
    if (text !== undefined) result.textContent = text;
    return result;
  }

  const heading = element("h2", "Schedule");
  heading.id = "core-schedule-heading";
  const status = element("p", "Loading schedule…");
  status.setAttribute("role", "status");
  panel.append(heading, status);

  renderSchedule();

  async function renderWab(cells, name, season) {
    const query = new URLSearchParams({ team: name, include_projection: "false" });
    if (season) query.set("season", season);
    const gameKey = game => JSON.stringify([
      game.contest_id ?? null, game.schedule_game_id ?? null, game.date, game.opponent,
    ]);
    const signed = new Intl.NumberFormat("en-US", {
      signDisplay: "exceptZero", minimumFractionDigits: 2, maximumFractionDigits: 2,
    });
    try {
      const response = await fetch(`/api/core/cutline?${query}`, { cache: "no-store" });
      if (!response.ok) throw new Error("WAB unavailable");
      const { games } = await response.json();
      let wins = 0;
      let expected = 0;
      let scored = false;
      const contributions = new Map();
      for (const game of games) {
        if (Number.isFinite(game.contribution)) {
          wins += Number(game.result === "W");
          expected += game.probability;
          scored = true;
        }
        contributions.set(gameKey(game), {
          impact: game.contribution, total: scored ? Number((wins - expected).toFixed(10)) : null,
          unavailable: game.unavailable,
        });
      }
      for (const { game, impact, total } of cells) {
        const wab = contributions.get(gameKey(game));
        if (!wab) continue;
        if (Number.isFinite(wab.impact)) impact.textContent = signed.format(wab.impact);
        if (wab.total !== null) total.textContent = wab.total.toFixed(2);
        if (wab.unavailable) impact.title = wab.unavailable;
      }
    } catch {
      for (const { impact } of cells) impact.title = "WAB unavailable";
    }
  }

  async function renderSchedule() {
    try {
      const response = await fetch(`/api/core/team-schedule?${params}`, { cache: "no-cache" });
      const data = await response.json();
      if (response.ok && data.team && data.team !== team) {
        const title = document.getElementById("team-name");
        if (title) title.textContent = data.team;
        document.title = `${data.team} Schedule | Agrest Analytics`;
      }
      if (!response.ok) throw new Error(data.detail || "Could not load schedule.");
      if (data.games.length === 0) {
        status.textContent = "No games available for this team and season.";
        return;
      }

      const wrapper = element("div");
      wrapper.className = "schedule-scroll";
      wrapper.tabIndex = 0;
      wrapper.setAttribute("role", "region");
      wrapper.setAttribute("aria-labelledby", heading.id);
      const table = element("table");
      const header = table.createTHead().insertRow();
      for (const [index, label] of [
        "Date", "Site", "Opponent", "Result", "Game Score", "Win %", "", "", "WAB", "Record",
        "Offensive Eff.", "Defensive Eff.", "Possessions"
      ].entries()) {
        const cell = element("th", label);
        cell.scope = "col";
        if (!label) cell.setAttribute("aria-label", index === 6 ? "Agrest Tier" : "Game WAB contribution");
        header.append(cell);
      }

      const body = table.createTBody();
      const displayDate = new Intl.DateTimeFormat("en-US", {
        month: "short", day: "numeric", year: "numeric", timeZone: "UTC"
      });
      const displayNumber = value => value === null ? "—" : value.toFixed(2);
      const displayPercent = new Intl.NumberFormat("en-US", {
        style: "percent", minimumFractionDigits: 1, maximumFractionDigits: 1
      });
      const wabCells = [];
      for (const game of data.games) {
        const row = body.insertRow();
        const projection = game.result === null ? game.projection : null;
        if (projection) row.classList.add("schedule-projected");
        const tier = game.tier == null ? "—" : `T${game.tier}${game.result ? ` ${game.result}` : ""}`;
        const values = [
          displayDate.format(new Date(`${game.date}T00:00:00Z`)),
          game.site ?? "—", game.opponent,
          projection ? `${projection.result} ${projection.score}` : game.result ?? "Scheduled",
          game.score ?? "—", projection ? displayPercent.format(Math.max(0.001, Math.min(projection.win_probability, 0.999))) : "—",
          tier, game.record ?? "—",
          displayNumber(game.offensive_efficiency),
          displayNumber(game.defensive_efficiency),
          displayNumber(game.possessions)
        ];
        for (const [index, value] of values.entries()) {
          if (projection && index === 4) continue;
          if (index === 7) {
            const impact = row.insertCell();
            const total = row.insertCell();
            if (game.result === "W" || game.result === "L") {
              impact.textContent = "—";
              total.textContent = "—";
              wabCells.push({ game, impact, total });
            }
          }
          const cell = row.insertCell();
          cell.textContent = value;
          if (index === 3) {
            cell.className = game.result === null ? "schedule-upcoming"
              : game.result === "W" ? "schedule-win" : "schedule-loss";
            if (projection) {
              cell.colSpan = 2;
              const away = game.site === "A";
              const homeCourt = away || game.site === "H";
              const own = projection.team ?? data.team ?? team;
              const opponent = projection.opponent ?? game.opponent;
              const matchup = new URLSearchParams({
                team_a: away ? opponent : own,
                team_b: away ? own : opponent,
                site: homeCourt ? "home" : "neutral",
                mode: "average",
              });
              if (data.season ?? season) matchup.set("season", data.season ?? season);
              const link = element("a", value);
              link.href = `/projection.html?${matchup}`;
              link.setAttribute("aria-label", `Open projection against ${game.opponent}: ${value}`);
              cell.replaceChildren(link);
            }
          }
          if (index === 5) cell.className = "schedule-win-probability";
          if (index === 6 && game.tier != null) {
            cell.title = `Opponent Core Ratings rank: ${game.opponent_rank}`;
          }
        }

      }

      const records = data.projected_record;
      const summary = table.createTFoot().insertRow();
      summary.insertCell().colSpan = 2;
      const label = element("th", "Projected Record");
      label.scope = "row";
      label.style.textAlign = "left";
      summary.append(label);
      summary.insertCell();
      const record = summary.insertCell();
      record.textContent = `${records?.overall ?? "—"} (${records?.conference ?? "—"})`;
      summary.insertCell().colSpan = header.cells.length - 5;

      wrapper.append(table);
      panel.append(wrapper);
      if (wabCells.length) renderWab(wabCells, data.team ?? team, data.season ?? season);
      status.textContent = data.has_schedule
        ? "Agrest Tiers use current opponent Core Ratings rank and game site."
        : "Completed games only · Full schedule data unavailable";
    } catch (error) {
      status.textContent = error.message;
    }
  }
})();
'''


@router.get("/core-team-schedule.js", include_in_schema=False)
def team_schedule_script():
    return Response(SCHEDULE_JS, media_type="application/javascript")


def read_player_stats(folder, team, aliases):
    def canonical(name):
        return team_key(aliases.get(team_key(name), name))

    def player_key(name):
        return " ".join(unicodedata.normalize("NFKC", name).casefold().split())

    def read_csv(path):
        with path.open(encoding="utf-8-sig", newline="") as handle:
            yield from csv.DictReader(handle)

    def rate(numerator, denominator, scale=1):
        if numerator is not None and denominator is not None and denominator > 0:
            return scale * numerator / denominator
        return None

    target = canonical(team)
    columns = ("points", "assists", "total_rebounds", "steals", "blocks", "fg3m",
               "fg3a", "ft_made", "ft_attempts", "fgm", "fga", "turnovers",
               "offensive_rebounds")

    players = defaultdict(list)
    team_seconds = defaultdict(float)
    for row in read_csv(folder / "player_box_scores.csv"):
        if canonical(row["team"]) != target:
            continue
        player = row["player"].strip()
        if not player or player.casefold() == "team":
            continue
        contest = row["contest_id"]
        seconds = numeric(row["seconds_played"])
        stats = {column: numeric(row[column]) for column in columns}
        players[player].append((contest, seconds, stats))
        if seconds is not None and seconds > 0:
            team_seconds[contest] += seconds

    rebounds = defaultdict(list)
    if players:
        contests = {contest for games in players.values() for contest, _, _ in games}
        for row in read_csv(folder / "team_box_scores.csv"):
            if row["contest_id"] in contests:
                column = "offensive_rebounds" if canonical(row["team"]) == target else "defensive_rebounds"
                rebounds[row["contest_id"]].append(numeric(row[column]))

    clip = {}
    clip_path = folder / "rankings_sos" / "crest_player_ratings.csv"
    if clip_path.is_file():
        for row in read_csv(clip_path):
            try:
                identity = json.loads(row["player_id"])
            except ValueError:
                continue
            if (isinstance(identity, list) and len(identity) == 2
                and all(isinstance(part, str) for part in identity)
                and canonical(identity[0]) == target):
                try:
                    value = float(row["crest"])
                except (TypeError, ValueError):
                    continue
                if math.isfinite(value):
                    clip[player_key(identity[1])] = value

    output = []
    for player, games in players.items():
        totals = {column: sum(stats[column] or 0 for _, _, stats in games) for column in columns}
        shot_plays = totals["fga"] + .44 * totals["ft_attempts"]
        minutes = [seconds / 60 for _, seconds, _ in games if seconds is not None]
        orb_opportunities = orb = 0
        for contest, seconds, stats in games:
            boards = rebounds[contest]
            if (seconds and team_seconds[contest] and len(boards) == 2
                and all(value is not None for value in boards)
                and stats["offensive_rebounds"] is not None):
                orb_opportunities += sum(boards) * seconds / (team_seconds[contest] / 5)
                orb += stats["offensive_rebounds"]
        output.append({
            "player": player,
            "clip": clip.get(player_key(player)),
            "mpg": rate(sum(minutes), len(minutes)),
            "ppg": rate(totals["points"], len(games)),
            "apg": rate(totals["assists"], len(games)),
            "rpg": rate(totals["total_rebounds"], len(games)),
            "spg": rate(totals["steals"], len(games)),
            "bpg": rate(totals["blocks"], len(games)),
            "fg3_pct": rate(totals["fg3m"], totals["fg3a"], 100),
            "ft_pct": rate(totals["ft_made"], totals["ft_attempts"], 100),
            "ts_pct": rate(totals["points"], 2 * shot_plays, 100),
            "efg_pct": rate(totals["fgm"] + .5 * totals["fg3m"], totals["fga"], 100),
            "to_pct": rate(totals["turnovers"], shot_plays + totals["turnovers"], 100),
            "orb_pct": rate(orb, orb_opportunities, 100),
            "ftr": rate(totals["ft_attempts"], totals["fga"]),
        })
    return sorted(output, key=lambda row: (-row["ppg"], row["player"].casefold()))


@router.get("/api/core/team-player-stats")
def team_player_stats(response: Response, team: str = Query(min_length=1),
                      season: int = Query(default=CURRENT_SEASON, ge=2000, le=2100)):
    folder = ROOT / "sportsdataverse_pbp" / "mbb" / str(season)
    if not (folder / "player_box_scores.csv").is_file():
        raise HTTPException(status_code=404, detail="Player stats are unavailable for this season.")
    try:
        players = read_player_stats(folder, team, aliases_for(season))
    except (OSError, KeyError, ValueError, csv.Error) as exc:
        raise HTTPException(status_code=503, detail="Player stats could not be read.") from exc
    response.headers["Cache-Control"] = "no-store"
    return {"players": players}
