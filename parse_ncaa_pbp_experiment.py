
import argparse
import hashlib
import io
import json
import re
import subprocess
import sys
import time
import unicodedata
from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import ExitStack, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode

import pandas as pd


# --------------------------------------------------
# SETTINGS
# --------------------------------------------------

DEFAULT_GAME_ID = 6644020

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_ROOT = BASE_DIR / "ncaa_pbp_test"


def get_period_number(period, base_periods=4):
    period_lower = str(period).strip().lower()

    period_map = {
        "1st period": 1,
        "2nd period": 2,
        "3rd period": 3,
        "4th period": 4,
        "1st quarter": 1,
        "2nd quarter": 2,
        "3rd quarter": 3,
        "4th quarter": 4,
        "1st half": 1,
        "2nd half": 2,
    }

    if period_lower in period_map:
        return period_map[period_lower]

    if period_lower in {"ot", "overtime"}:
        return base_periods + 1

    ot_match = re.search(r"(\d+)(?:st|nd|rd|th)?\s*(?:ot|overtime)", period_lower)

    if ot_match:
        return base_periods + int(ot_match.group(1))

    return None


def clock_to_seconds(clock):
    """
    Convert NCAA MM:SS:hundredths clock into seconds remaining.

    Example:
    09:56:00 = 596.00 seconds
    00:49:70 = 49.70 seconds

    Returns None for invalid or missing clocks.
    """

    if not clock:
        return None

    match = re.fullmatch(r"(\d+):(\d{2})(?:[:.](\d{1,2}))?", clock.strip())

    if not match:
        return None

    minutes = int(match.group(1))
    seconds = int(match.group(2))
    hundredths = int((match.group(3) or "0").ljust(2, "0"))

    if seconds >= 60 or hundredths >= 100:
        return None

    return minutes * 60 + seconds + hundredths / 100


def classify_event(event_text, row_type):
    text = event_text.lower()
    if "substitution" in text or "subbing" in text:
        return "substitution"
    if row_type == "game_marker":
        return "game_marker"

    if "jumpball" in text:
        return "jump_ball"

    if "foulon" in text:
        return "foul_drawn"

    if "foul" in text:
        return "foul_committed"

    if "freethrow" in text:
        return "free_throw"

    if "3pt" in text or "3-point" in text:
        return "three_point_shot"

    if "2pt" in text or "2-point" in text:
        return "two_point_shot"

    if "rebound" in text:
        return "rebound"

    if "assist" in text:
        return "assist"

    if "turnover" in text:
        return "turnover"

    if "steal" in text:
        return "steal"

    if "block" in text:
        return "block"


    if "timeout" in text:
        return "timeout"

    if "violation" in text:
        return "violation"

    return "other"


# --------------------------------------------------
# LOAD HTML
# --------------------------------------------------

def open_chrome(chromedriver=None, chrome_profile=None):
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.service import Service
    except ImportError as exc:
        raise RuntimeError("Install Selenium to download games: python -m pip install selenium") from exc

    options = webdriver.ChromeOptions()
    if chrome_profile:
        options.add_argument(f"--user-data-dir={chrome_profile.resolve()}")
    if chromedriver:
        return webdriver.Chrome(service=Service(str(chromedriver)), options=options)
    return webdriver.Chrome(options=options)


class NcaaAccessError(RuntimeError):
    """The site explicitly denied or limited access."""


class NcaaRateLimit(NcaaAccessError):
    """NCAA explicitly reported too many requests."""


def fetch_game_page(driver, game_id, debug_path=None, *, review_terms=False):
    from bs4 import BeautifulSoup
    from selenium.webdriver.support.ui import WebDriverWait

    url = f"https://stats.ncaa.org/contests/{game_id}/play_by_play"
    prompted = False

    def blocked(html, message, error_type=NcaaAccessError):
        if debug_path is not None:
            try:
                debug_path.write_text(html, encoding="utf-8")
            except OSError as exc:
                message += f" Could not save the response: {exc}"
            else:
                message += f" Response saved to {debug_path}."
        raise error_type(message)

    def ready(browser):
        nonlocal prompted
        html = browser.page_source
        soup = BeautifulSoup(html, "html.parser")
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        page_text = title + " " + soup.get_text(" ", strip=True)[:1000]
        if soup.select_one("form[action='/stats_terms']"):
            if review_terms and sys.stdin.isatty() and not prompted:
                prompted = True
                print("Review the NCAA Terms and Conditions in Chrome. If you agree, continue there.", flush=True)
                input("Press Enter after Chrome finishes loading, or Ctrl+C to stop: ")
                if not has_ncaa_terms(browser.page_source) and browser.current_url != url:
                    browser.get(url)
                # Check the new page before the short wait timer can expire.
                return ready(browser)
            blocked(html, "NCAA is asking for a manual Terms and Conditions review.")
        if re.search(r"too many requests|rate limit|^429\b", page_text, re.I):
            blocked(html, "NCAA returned a rate limit page.", NcaaRateLimit)
        if re.search(r"access denied|403 forbidden|you don['’]t have permission|errors\.edgesuite\.net",
                     page_text, re.I):
            blocked(html, "NCAA returned an access denial page.")
        if soup.select_one(".card .card-body table tbody tr td:nth-child(4)"):
            return html
        return False

    print(f"Downloading NCAA game {game_id}", flush=True)
    driver.get(url)
    return WebDriverWait(driver, 20).until(ready, message=f"No play-by-play table for game {game_id}.")


def download_game(game_id, chromedriver=None, chrome_profile=None):
    with open_chrome(chromedriver, chrome_profile) as driver:
        driver.set_page_load_timeout(30)
        return fetch_game_page(driver, game_id, review_terms=True)


SCOREBOARD_URL = "https://stats.ncaa.org/season_divisions/18983/livestream_scoreboards"
PILOT_COLUMNS = ["game_id", "date", "away_team", "home_team", "away_points", "home_points", "neutral"]


def has_ncaa_terms(html):
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    return soup.select_one("form[action='/stats_terms']") is not None


def parse_scoreboard(html, game_date):
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    if soup.select_one("form[action='/stats_terms']"):
        raise ValueError("NCAA returned its Terms and Conditions page, with no scoreboard data.")
    page_text = soup.get_text(" ", strip=True)
    if re.search(r"too many requests|rate limit|^429\b", page_text[:1000], re.I):
        raise NcaaRateLimit("NCAA rate limited the scoreboard.")
    if re.search(r"access denied|you don['’]t have permission|errors\.edgesuite\.net|403 forbidden", page_text[:1000], re.I):
        raise NcaaAccessError("NCAA denied access to or rate limited the scoreboard.")
    date_field = soup.select_one("input[name='game_date']")
    if date_field and date_field.get("value"):
        expected_date = game_date.strftime("%m/%d/%Y")
        if date_field["value"].strip() not in {expected_date, game_date.isoformat()}:
            raise ValueError(f"Scoreboard shows {date_field['value']} instead of {expected_date}.")

    games = []
    game_tables = {}
    unfinished_games = 0
    contest_rows = soup.select("tr[id^='contest_']")
    for row in contest_rows:
        table = row.find_parent("table")
        if table is None:
            continue
        _, rows = game_tables.setdefault(id(table), (table, []))
        rows.append(row)
    for table, rows in game_tables.values():
        if len(rows) != 2:
            raise ValueError("Unexpected scoreboard team rows.")
        explicit_final = table.select_one(".livestream_game_over") is not None or any(re.fullmatch(
            r"(?:final(?:\s*[/(-]?\s*(?:(?:\d+\s*)?OT|overtime)\s*\)?)?"
            r"|F(?:\s*/\s*\d*OT)?|end of (?:the )?game|completed)",
            text.strip(), re.I
        ) for text in table.stripped_strings)
        score_cells = [row.select_one("[id^='score_']") for row in rows]
        scores = [cell.get_text(strip=True) if cell else "" for cell in score_cells]
        scored = all(score.isdigit() for score in scores) and any(int(score) for score in scores)
        live = table.select_one("a[target='LIVE_BOX_SCORE']")
        archived_box = table.select_one(
            "a[target^='box_score_'][href*='/box_score'], a[href*='/final_box_score']"
        )
        archived_final = game_date < date.today() and archived_box and not live and scored and (
            int(scores[0]) != int(scores[1])
        )
        if not (explicit_final or archived_final):
            if scored and not live and game_date < date.today():
                raise ValueError(f"Found a scored historical game ({'–'.join(scores)}) without a recognizable final status.")
            if not live and not any(re.search(
                r"\b(?:canceled|cancelled|postponed|abandoned|suspended)\b", text, re.I
            ) for text in table.stripped_strings):
                unfinished_games += 1
            continue

        links = table.select("a[href*='/contest']")
        ids = {
            match.group(1)
            for link in links
            if (match := re.search(
                r"/contests/(?:livestream_scoreboards/)?([1-9]\d*)(?:/|[?#]|$)", link["href"]
            ))
        }
        sides = []
        for row, score in zip(rows, scores):
            team_cell = row.select_one("td.opponents_min_width")
            if team_cell is None:
                team_cell = row.select_one("a.skipMask") or row.select_one("a[href*='/teams/']")
            name = team_cell.get_text(" ", strip=True) if team_cell else ""
            name = re.sub(r"\s+\(\d+-\d+(?:-\d+)?\)$", "", name)
            if not name or not score.isdigit():
                raise ValueError(f"Could not read a finished game's team or score ({row.get('id')}).")
            sides.append((name, score))
        if len(ids) != 1:
            raise ValueError("Could not identify a unique NCAA contest ID for a finished game.")
        (away_team, away_points), (home_team, home_points) = sides
        neutral = "1" if re.search(r"\bneutral(?: site)?\b", table.get_text(" ", strip=True), re.I) else ""
        games.append(dict(zip(PILOT_COLUMNS, (
            ids.pop(), game_date.isoformat(), away_team, home_team, away_points, home_points, neutral
        ))))

    if contest_rows and not game_tables:
        raise ValueError("Found contest rows outside a game table.")
    if not games and unfinished_games and game_date < date.today():
        raise ValueError(f"Found {unfinished_games} historical game table(s) but no recognizable finals.")
    if not game_tables and not (
        re.search(r"\bno (?:games|contests|results)(?: found| scheduled| available)?\b", page_text, re.I)
    ):
        title = soup.title.get_text(" ", strip=True)[:120] if soup.title else "(none)"
        raise ValueError(f"Unrecognized scoreboard layout. Page title: {title!r}.")
    return games


def collect_scoreboard(args, wait_for_request):
    backfill = args.scoreboard_backfill is not None
    start_date = args.scoreboard_backfill or args.scoreboard_pilot
    last_date = args.through or min(date.today(), date(start_date.year + (start_date.month >= 7), 4, 30))
    if last_date < start_date:
        raise ValueError("--through must be on or after the start date.")
    cache_dir = args.scoreboard_html_dir or args.output_dir / "scoreboards"
    cache_dir.mkdir(parents=True, exist_ok=True)
    games = {}
    access_error = None
    with ExitStack() as stack:
        driver = None
        game_date = start_date
        while game_date <= last_date and (backfill or len(games) < 50):
            path = cache_dir / f"{game_date.isoformat()}_scoreboard.html"
            if path.is_file() and not args.refresh_scoreboards:
                html = path.read_text(encoding="utf-8")
            elif args.cached_only:
                raise FileNotFoundError(f"Missing scoreboard HTML: {path}")
            else:
                from selenium.common.exceptions import InvalidSessionIdException, TimeoutException
                from urllib3.exceptions import ProtocolError

                query = urlencode({
                    "utf8": "✓", "season_division_id": "", "game_date": game_date.strftime("%m/%d/%Y"),
                    "conference_id": 0, "tournament_id": "", "commit": "Submit"
                })
                url = f"{SCOREBOARD_URL}?{query}"
                for attempt in range(2):
                    try:
                        if driver is None:
                            driver = stack.enter_context(open_chrome(args.chromedriver, args.chrome_profile))
                            driver.set_page_load_timeout(45)
                        wait_for_request()
                        driver.get(url)
                        html = driver.page_source
                        break
                    except (ConnectionError, ProtocolError, InvalidSessionIdException, TimeoutException) as exc:
                        if attempt:
                            raise RuntimeError(f"{game_date}: ChromeDriver connection failed after one retry.") from exc
                        print(f"{game_date}: ChromeDriver connection failed. Retrying once.", flush=True)
                        stack.close()
                        driver = None
                if has_ncaa_terms(html) and sys.stdin.isatty():
                    print(
                        "NCAA is asking you to review its Terms and Conditions in the Chrome window. "
                        "If you agree, continue in Chrome, then return here.",
                        flush=True
                    )
                    input("Press Enter after the NCAA page opens, or Ctrl+C to stop: ")
                    html = driver.page_source
                    if not has_ncaa_terms(html) and driver.current_url != url:
                        wait_for_request()
                        driver.get(url)
                        html = driver.page_source

            try:
                daily_games = parse_scoreboard(html, game_date)
            except (ValueError, NcaaAccessError) as exc:
                debug_path = path.with_name(f"{game_date.isoformat()}_scoreboard_debug.html")
                debug_path.write_text(html, encoding="utf-8")
                message = f"{game_date}: {exc} Page saved to {debug_path}."
                if backfill and isinstance(exc, NcaaAccessError) and games:
                    access_error = type(exc)(message)
                    break
                if isinstance(exc, NcaaRateLimit):
                    raise NcaaRateLimit(message) from exc
                raise ValueError(message) from exc
            if (not path.exists() or args.refresh_scoreboards) and game_date < date.today():
                path.write_text(html, encoding="utf-8")
            for game in daily_games:
                games.setdefault(game["game_id"], game)
                if not backfill and len(games) == 50:
                    break
            selected = f"{len(games)} selected" if backfill else f"{len(games)}/50 selected"
            print(f"{game_date}: {len(daily_games)} completed games, {selected}", flush=True)
            game_date += timedelta(days=1)

    return pd.DataFrame(games.values(), columns=PILOT_COLUMNS), access_error


def save_status_checkpoint(results, schedule, next_index, status_path):
    """Persist progress after each game so interrupted backfills resume cleanly."""
    rows = list(results)
    for game in schedule.iloc[next_index:].itertuples(index=False):
        rows.append({
            "game_id": game.game_id,
            "d1_vs_d1": game.d1_vs_d1,
            "status": "pending",
            "detail": "Not attempted yet.",
        })
    temporary_path = status_path.with_suffix(".csv.tmp")
    pd.DataFrame(rows).to_csv(temporary_path, index=False)
    temporary_path.replace(status_path)


def run_pilot(args, parser):
    backfill = args.scoreboard_backfill is not None or args.backfill_schedule is not None
    output_prefix = "season_backfill" if backfill else "pilot"
    last_request = None

    def wait_for_request():
        nonlocal last_request
        if last_request is not None:
            delay = args.request_interval - (time.monotonic() - last_request)
            if delay > 0:
                time.sleep(delay)
        last_request = time.monotonic()

    def team_key(name):
        return " ".join(unicodedata.normalize("NFKC", name).casefold().split())

    d1_names = set()
    if args.d1_teams:
        try:
            roster = pd.read_csv(args.d1_teams, dtype=str, keep_default_na=False)
            d1_names = {team_key(name) for name in roster["team"]} - {""}
            if not d1_names:
                raise ValueError("The team column is empty.")
        except (OSError, ValueError, KeyError) as exc:
            parser.error(f"Could not read the Division I roster CSV (expected a team column): {exc}")

    scoreboard_access_error = None
    if args.scoreboard_pilot or args.scoreboard_backfill:
        try:
            schedule, scoreboard_access_error = collect_scoreboard(args, wait_for_request)
        except NcaaRateLimit as exc:
            print(exc, flush=True)
            return 75
        except KeyboardInterrupt:
            parser.exit(130, "\nScoreboard collection stopped. Saved scoreboards can be reused on the next run.\n")
        except Exception as exc:
            parser.exit(1, f"Could not collect NCAA scoreboard games: {exc}\n")
        args.output_dir.mkdir(parents=True, exist_ok=True)
        if schedule.empty:
            parser.exit(1, "No completed games found in the supplied dates.\n")
    else:
        schedule_path = args.backfill_schedule or args.pilot
        try:
            schedule = pd.read_csv(schedule_path, dtype=str, keep_default_na=False)
        except (OSError, ValueError) as exc:
            parser.error(f"Could not read schedule {schedule_path}: {exc}")
    if scoreboard_access_error:
        print(f"{scoreboard_access_error}\nProcessing saved games only. "
              "Rerun the same date range later to resume discovery.", flush=True)
    cached_only = args.cached_only or scoreboard_access_error is not None
    missing = set(PILOT_COLUMNS) - set(schedule)
    if missing:
        parser.error(f"Schedule is missing columns: {', '.join(sorted(missing))}")
    if schedule.empty or (not backfill and len(schedule) > 50) or schedule["game_id"].duplicated().any():
        parser.error("Schedules must contain unique game IDs. The 50-game limit applies to pilot runs.")
    if not schedule["game_id"].str.fullmatch(r"[1-9][0-9]*").all():
        parser.error("Pilot game IDs must be positive integers.")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    schedule["d1_vs_d1"] = (
        schedule["away_team"].map(team_key).isin(d1_names)
        & schedule["home_team"].map(team_key).isin(d1_names)
    )
    if backfill:
        d1_count = int(schedule["d1_vs_d1"].sum())
        print(
            f"Backfill queue: {len(schedule)} completed games; {d1_count} confirmed D1-vs-D1; "
            f"{d1_count if args.ratings_only else len(schedule)} games in scope for HTML and play-by-play. "
            f"Live requests are spaced {args.request_interval:g}s apart.",
            flush=True,
        )
    schedule_path = args.output_dir / f"{output_prefix}_schedule.csv"
    status_path = args.output_dir / f"{output_prefix}_status.csv"
    schedule.to_csv(schedule_path, index=False)
    results = []
    verified = []
    stop_code = 75 if isinstance(scoreboard_access_error, NcaaRateLimit) else int(scoreboard_access_error is not None)
    driver = None
    browser_errors = (OSError, RuntimeError)
    if not cached_only:
        try:
            from selenium.common.exceptions import TimeoutException, WebDriverException
            from urllib3.exceptions import ProtocolError
            browser_errors += (WebDriverException, ProtocolError)
        except ImportError:
            TimeoutException = TimeoutError
    with ExitStack() as browser_session:
        for game_index, game in enumerate(schedule.itertuples(index=False)):
            folder = args.output_dir / game.game_id
            raw_name = f"{game.game_id}_raw.html"
            raw_path = folder / raw_name
            plays_path = folder / f"{game.game_id}_plays_parsed.csv"
            summary_path = folder / f"{game.game_id}_team_game.csv"
            status = {"game_id": game.game_id, "d1_vs_d1": game.d1_vs_d1, "status": "failed", "detail": ""}
            if args.ratings_only and not game.d1_vs_d1:
                status.update(status="skipped", detail="Not a confirmed D1-vs-D1 game.")
                results.append(status)
                save_status_checkpoint(results, schedule, game_index + 1, status_path)
                continue
            halt_after_checkpoint = False
            try:
                int(game.away_points)
                int(game.home_points)
                if not game.away_team.strip() or not game.home_team.strip() or game.away_team == game.home_team:
                    raise ValueError("Supply two distinct team names as shown in the NCAA play-by-play.")
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", game.date) or game.neutral not in {"0", "1", ""}:
                    raise ValueError("Use YYYY-MM-DD for date and 0, 1 or blank for neutral.")
                legacy_raw_path = args.output_dir / raw_name
                cached = raw_path.is_file() or legacy_raw_path.is_file()
                missing_game_files = backfill and (not cached or not plays_path.is_file())
                if args.reparse or not summary_path.is_file() or missing_game_files:
                    if cached_only and not cached:
                        status["status"] = "pending"
                        raise ValueError(f"Missing saved HTML: {raw_name}")
                    folder.mkdir(parents=True, exist_ok=True)
                    if not cached:
                        if driver is None:
                            driver = browser_session.enter_context(open_chrome(args.chromedriver, args.chrome_profile))
                            driver.set_page_load_timeout(30)
                        wait_for_request()
                        try:
                            debug_path = folder / f"{game.game_id}_download_debug.html"
                            html = fetch_game_page(driver, game.game_id, debug_path, review_terms=True)
                        except TimeoutException as exc:
                            raise ValueError(f"NCAA play-by-play timed out for {game.game_id}.") from exc
                        temporary_path = raw_path.with_suffix(".html.tmp")
                        temporary_path.write_text(html, encoding="utf-8")
                        temporary_path.replace(raw_path)
                    input_path = raw_path if raw_path.is_file() else legacy_raw_path
                    command = [sys.executable, str(Path(__file__).resolve()), "--input", str(input_path),
                               "--output-dir", str(args.output_dir)]
                    with (folder / "pilot_parse.log").open("w", encoding="utf-8") as log:
                        attempt = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=150)
                    if attempt.returncode:
                        raise ValueError(f"Parser exited with code {attempt.returncode}. See {folder / 'pilot_parse.log'}")

                counts = pd.read_csv(summary_path)
                expected = {game.away_team: int(game.away_points), game.home_team: int(game.home_points)}
                actual = counts.set_index("team")["full_points"].to_dict()
                if len(counts) != 2 or actual != expected:
                    raise ValueError(f"Final score mismatch. Expected {expected}, parsed {actual}.")
                if not counts["regulation_periods"].eq(2).all():
                    raise ValueError("Pilot expects men's games with two regulation halves.")
                if not counts[["full_possessions", "competitive_possessions"]].gt(0).all().all():
                    raise ValueError("Nonpositive possession estimate.")
                venues = counts["team"].map({game.away_team: "away", game.home_team: "home"})
                if game.neutral != "0":
                    venues = "neutral" if game.neutral == "1" else "unknown"
                counts = counts.assign(
                    game_id=game.game_id, date=game.date,
                    opponent=counts["team"].map({game.away_team: game.home_team, game.home_team: game.away_team}),
                    venue=venues, d1_vs_d1=game.d1_vs_d1
                )
                verified.append(counts)
                status["status"] = "verified"
            except (KeyboardInterrupt, *browser_errors) as exc:
                if isinstance(exc, KeyboardInterrupt):
                    status.update(status="interrupted", detail="Stopped by user.")
                    stop_code = 130
                    halt_after_checkpoint = True
                elif isinstance(exc, NcaaAccessError):
                    status.update(status="blocked", detail=f"{exc} Continuing with saved games only.")
                    stop_code = 75 if isinstance(exc, NcaaRateLimit) else 1
                    cached_only = True
                else:
                    status.update(status="interrupted", detail=str(exc))
                    stop_code = 1
                    halt_after_checkpoint = True
            except (ValueError, KeyError, subprocess.TimeoutExpired) as exc:
                status["detail"] = str(exc)
            results.append(status)
            print(f"{game.game_id}: {status['status']} {status['detail']}", flush=True)
            save_status_checkpoint(results, schedule, game_index + 1, status_path)
            if halt_after_checkpoint:
                break

    for game in schedule.iloc[len(results):].itertuples(index=False):
        results.append({"game_id": game.game_id, "d1_vs_d1": game.d1_vs_d1,
                        "status": "pending", "detail": "Run stopped before this game."})

    pd.DataFrame(results).to_csv(status_path, index=False)
    team_games = pd.concat(verified, ignore_index=True) if verified else pd.DataFrame(columns=[
        "team", "full_points", "full_possessions", "competitive_points",
        "competitive_possessions", "regulation_periods", "game_id", "date", "opponent", "venue", "d1_vs_d1"
    ])
    team_games.to_csv(args.output_dir / f"{output_prefix}_all_team_games.csv", index=False)
    ratings_games = team_games.loc[team_games["d1_vs_d1"].eq(True)]
    ratings_games.to_csv(args.output_dir / f"{output_prefix}_team_games.csv", index=False)
    print(f"Ratings input: {ratings_games['game_id'].nunique()} verified D1-vs-D1 games.")
    if not d1_names:
        print("Supply --d1-teams with the season's Division I roster to populate the ratings input.")
    print(f"Verified {len(verified)} of {len(schedule)} supplied games.")
    expected_games = int(schedule["d1_vs_d1"].sum()) if args.ratings_only else len(schedule)
    return stop_code or int(len(verified) != expected_games)


SPORTSDATAVERSE_COLUMNS = [
    "contest_id", "season", "period", "clock", "away", "home",
    "away_score", "home_score", "event_team", "event_description",
]


SPORTSDATAVERSE_OPTIONAL_COLUMNS = ["assist_player", "shot_value", "event_result", "player_1_clean_name"]
SPORTSDATAVERSE_SHOT_TYPES = {"1": "free_throw", "2": "two_point_shot", "3": "three_point_shot"}


def sportsdataverse_columns(available):
    return SPORTSDATAVERSE_COLUMNS + [
        column for column in SPORTSDATAVERSE_OPTIONAL_COLUMNS if column in available
    ]


def load_sportsdataverse_records(path, game_id, league):
    """Normalize a SportsDataverse NCAA release to the HTML parser's play rows."""
    if path.suffix.lower() == ".parquet":
        try:
            import polars as pl
        except ImportError as exc:
            raise ValueError("Install polars to read Parquet, or pass the exported CSV.") from exc
        snapshot = pl.scan_parquet(path)
        plays = (
            snapshot
            .filter(pl.col("contest_id").cast(pl.String) == str(game_id))
            .select(sportsdataverse_columns(snapshot.collect_schema().names()))
            .collect()
            .to_dicts()
        )
    else:
        plays = []
        headers = pd.read_csv(path, nrows=0, encoding="utf-8-sig").columns
        for chunk in pd.read_csv(path, usecols=sportsdataverse_columns(headers), dtype=str, keep_default_na=False,
                                 chunksize=50_000, encoding="utf-8-sig"):
            plays.extend(chunk.loc[chunk["contest_id"].eq(str(game_id))].to_dict("records"))

    if not plays:
        raise ValueError(f"Contest {game_id} was not found in {path}.")
    return normalize_sportsdataverse_plays(plays, game_id, league)


def normalize_sportsdataverse_plays(plays, game_id, league):
    season = int(plays[0]["season"])
    halves = league == "mbb" or season <= 2015
    labels = ("1st Half", "2nd Half") if halves else (
        "1st Quarter", "2nd Quarter", "3rd Quarter", "4th Quarter"
    )
    row_numbers = Counter()
    records = []
    # Keep the release order within each period, including at tied clocks.
    for play in plays:
        number = int(play["period"])
        if number < 1:
            raise ValueError(f"Invalid period {number} in contest {game_id}.")
        period = labels[number - 1] if number <= len(labels) else f"{number - len(labels)} OT"
        clock = str(play["clock"] or "")
        period_length = 2400 // len(labels) if number <= len(labels) else 300
        seconds = clock_to_seconds(clock)
        if seconds is None or not 0 <= seconds <= period_length:
            raise ValueError(f"Invalid {league.upper()} game clock {clock!r} in {period}.")
        description = str(play["event_description"] or "").strip()
        assist = str(play.get("assist_player") or "").strip()
        if assist:
            # Restore a separate assist record for the existing box-score code.
            description = re.sub(r"\s+-\s+[^,]+,\s*assist\s*$", "", description, flags=re.I)
        score = ""
        if all(play[key] not in ("", None) for key in ("away_score", "home_score")):
            score = f"{int(play['away_score'])}-{int(play['home_score'])}"
        player, separator, _ = description.partition(",")
        player = player.strip() if separator else ""
        shot_result = str(play.get("event_result") or "").strip().lower()
        shot_type = SPORTSDATAVERSE_SHOT_TYPES.get(str(play.get("shot_value")).strip())
        if shot_result not in {"made", "missed"}:
            shot_type = None
        elif shot_type and not player:
            player = str(play.get("player_1_clean_name") or "").strip()
        record = {
            "game_id": game_id,
            "period": period,
            "clock_raw": clock,
            "left_team": play["away"],
            "right_team": play["home"],
            "team": play["event_team"] or "",
            "player": player,
            "source_shot_type": shot_type,
            "source_shot_result": shot_result if shot_type else None,
            "event_text": description,
            "score": score,
            "row_type": "player_event" if player else "game_marker",
        }
        row_numbers[number] += 1
        records.append(dict(record, row_number=row_numbers[number]))
        if assist:
            row_numbers[number] += 1
            records.append(dict(record, row_number=row_numbers[number], player=assist,
                                event_text=f"{assist}, assist", row_type="player_event",
                                source_shot_type=None, source_shot_result=None))
    return records


def crest_team_key(name):
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


parser = argparse.ArgumentParser(description="Download and analyze an NCAA play-by-play game.")
parser.add_argument("--game-id", type=int, help=f"NCAA contest ID (default: {DEFAULT_GAME_ID}).")
parser.add_argument("--input", type=Path, help="Use NCAA HTML or a SportsDataverse NCAA CSV/Parquet file.")
parser.add_argument("--season-batch", action="store_true",
                    help="Compile every contest from a SportsDataverse season Parquet file.")
parser.add_argument("--comparison-rankings", action="store_true",
                    help="Write an isolated season run and competitive-efficiency rankings CSV.")
parser.add_argument("--league", choices=("mbb", "wbb"),
                    help="Required for SportsDataverse input to set the regulation period format.")
parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_ROOT,
                    help="Root output folder. Each game gets its own subfolder.")
parser.add_argument("--chromedriver", type=Path, help="Optional path to a local ChromeDriver.")
parser.add_argument("--chrome-profile", type=Path, help="Chrome profile folder for NCAA downloads.")
parser.add_argument(
    "--reference-minutes", type=Path,
    help="Box-score CSV with team, player, and official_minutes (decimal minutes or MM:SS)."
)
parser.add_argument(
    "--minutes-tolerance", type=float, default=1.0,
    help="Maximum absolute difference in seconds for a match (default: 1)."
)
pilot_mode = parser.add_mutually_exclusive_group()
pilot_mode.add_argument("--pilot", type=Path, help="Run a men's pilot from a CSV with official final scores.")
pilot_mode.add_argument("--scoreboard-pilot", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="Find and run the first 50 finished men's games starting on this date.")
pilot_mode.add_argument("--scoreboard-backfill", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="Process all finished men's games from this date through --through, resuming from saved game files.")
pilot_mode.add_argument("--backfill-schedule", type=Path, metavar="CSV",
                        help="Process a saved season schedule directly, without fetching daily scoreboards.")
parser.add_argument("--through", type=date.fromisoformat, metavar="YYYY-MM-DD",
                    help="Last date to check in scoreboard mode.")
parser.add_argument("--scoreboard-html-dir", type=Path, help="Folder containing YYYY-MM-DD_scoreboard.html files.")
parser.add_argument("--refresh-scoreboards", action="store_true", help="Download scoreboard pages again instead of using cached copies.")
parser.add_argument("--cached-only", action="store_true", help="Pilot only: skip games without saved HTML.")
parser.add_argument("--d1-teams", type=Path, help="Division I roster CSV with a team column for the pilot or CREST export.")
parser.add_argument("--reparse", action="store_true", help="Pilot only: rebuild summaries from cached HTML.")
parser.add_argument("--request-interval", type=float, default=30.0,
                    help="Minimum seconds between live scoreboard and game requests (default: 30).")
parser.add_argument("--ratings-only", action="store_true",
                    help="Pilot only: skip parsing non-D1 matchups and keep their schedule rows.")
parser.add_argument("--export-lineup-possessions", action="store_true",
                    help="Write the possession-level CREST input Parquet.")
args = parser.parse_args()
scoreboard_mode = args.scoreboard_pilot or args.scoreboard_backfill
batch_mode = scoreboard_mode or args.pilot or args.backfill_schedule
if not 0 <= args.request_interval < float("inf"):
    parser.error("--request-interval must be finite and nonnegative")
if args.ratings_only and not (args.d1_teams and batch_mode):
    parser.error("--ratings-only requires a batch mode and --d1-teams")
if args.export_lineup_possessions:
    if batch_mode or not args.d1_teams:
        parser.error("--export-lineup-possessions requires --d1-teams and a single game or --season-batch")
    try:
        roster = pd.read_csv(args.d1_teams, dtype=str, keep_default_na=False)
        args.crest_d1_names = {crest_team_key(team) for team in roster["team"]} - {""}
        if not args.crest_d1_names:
            raise ValueError("The team column is empty.")
    except (OSError, ValueError, KeyError) as exc:
        parser.error(f"Could not read the Division I roster CSV: {exc}")
if args.comparison_rankings and not (args.season_batch and args.d1_teams):
    parser.error("--comparison-rankings requires --season-batch and --d1-teams")
if args.d1_teams and not (batch_mode or args.export_lineup_possessions or args.comparison_rankings):
    parser.error("--d1-teams requires a batch mode")
if args.refresh_scoreboards and (not scoreboard_mode or args.cached_only):
    parser.error("--refresh-scoreboards requires a scoreboard mode and live downloads")
if (scoreboard_mode or args.backfill_schedule) and args.chrome_profile is None:
    args.chrome_profile = args.output_dir / "ncaa_chrome_profile"
if (args.through or args.scoreboard_html_dir) and not scoreboard_mode:
    parser.error("--through and --scoreboard-html-dir require a scoreboard mode")
if batch_mode:
    if args.input or args.game_id or args.reference_minutes or args.league or args.season_batch:
        parser.error("Batch modes cannot be combined with --input, --game-id, or --reference-minutes")
    for attempt in range(4):
        result = run_pilot(args, parser)
        if result != 75 or attempt == 3 or not (args.scoreboard_backfill or args.backfill_schedule):
            raise SystemExit(result)
        minutes = 30 * 2 ** attempt
        print(f"NCAA reported a rate limit. Resuming from cache in {minutes} minutes.", flush=True)
        try:
            time.sleep(minutes * 60)
        except KeyboardInterrupt:
            raise SystemExit(130)
if args.cached_only or args.reparse:
    parser.error("--cached-only and --reparse require a batch mode")
if not 0 <= args.minutes_tolerance < float("inf"):
    parser.error("--minutes-tolerance must be finite and nonnegative")
if args.game_id is not None and args.game_id <= 0:
    parser.error("--game-id must be positive")

sportsdataverse_input = args.input and args.input.suffix.lower() in {".csv", ".parquet"}
if sportsdataverse_input and not args.league:
    parser.error("--league is required for SportsDataverse CSV or Parquet input")
if args.league and not sportsdataverse_input:
    parser.error("--league is only used with SportsDataverse input")

input_match = re.fullmatch(r"([1-9][0-9]*)_raw\.html", args.input.name) if args.input else None
if sportsdataverse_input and args.input.suffix.lower() == ".csv":
    csv_match = re.fullmatch(r"ncaa_(mbb|wbb)_([1-9][0-9]{5,})\.csv", args.input.name)
    if csv_match:
        if csv_match.group(1) != args.league:
            parser.error("--league does not match the SportsDataverse CSV filename")
        input_match = csv_match
input_game_id = int(input_match.groups()[-1]) if input_match else None
if args.game_id is not None and input_game_id is not None and args.game_id != input_game_id:
    parser.error("--game-id does not match the input filename")
if args.input and input_game_id is None and args.game_id is None and not args.season_batch:
    parser.error("provide --game-id for season files or inputs without a recognized game filename")

if sportsdataverse_input and args.output_dir == DEFAULT_OUTPUT_ROOT:
    args.output_dir = BASE_DIR / "sportsdataverse_pbp"


def process_game(args, GAME_ID, records=None):
    game_dir = args.output_dir / str(GAME_ID)
    raw_name = f"{GAME_ID}_raw.html"
    cache_path = game_dir / raw_name
    OUTPUT_FILE = game_dir / f"{GAME_ID}_plays_parsed.csv"

    if records is not None:
        input_path = args.input
    elif sportsdataverse_input:
        input_path = args.input
        try:
            print(f"Reading SportsDataverse contest {GAME_ID} from {input_path}")
            records = load_sportsdataverse_records(input_path, GAME_ID, args.league)
        except Exception as exc:
            parser.exit(1, f"Could not load SportsDataverse contest {GAME_ID}: {exc}\n")
    else:
        try:
            if args.input:
                input_path = args.input
            elif cache_path.is_file():
                input_path = cache_path
            elif (args.output_dir / raw_name).is_file():
                input_path = args.output_dir / raw_name
            else:
                input_path = None

            if input_path is None:
                profile = args.chrome_profile or args.output_dir / "ncaa_chrome_profile"
                html = download_game(GAME_ID, args.chromedriver, profile)
            else:
                print(f"Reading {input_path}")
                html = input_path.read_text(encoding="utf-8")
        except Exception as exc:
            parser.exit(1, f"Could not load game {GAME_ID}: {exc}\n"
                           "You can pass manually saved NCAA HTML with --input.\n")

        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")


        # --------------------------------------------------
        # EXTRACT PERIOD CARDS
        # --------------------------------------------------

        for card in soup.find_all("div", class_="card"):
            header = card.find("div", class_="card-header", recursive=False)

            if header:
                print(repr(header.get_text(" ", strip=True)))

        records = []

        for card in soup.find_all("div", class_="card"):

            # Only accept direct children
            header = card.find("div", class_="card-header", recursive=False)
            body = card.find("div", class_="card-body", recursive=False)

            if not header or not body:
                continue

            period = header.get_text(" ", strip=True)
            period_lower = period.lower()

            # Recognize men's halves, women's quarters, and overtime
            is_game_period = bool(
                re.search(r"(period|half|quarter|overtime|\bot\b)", period_lower, re.IGNORECASE)
            )

            if not is_game_period:
                continue

            table = body.find("table")

            if not table:
                continue

            thead = table.find("thead", recursive=False)
            tbody = table.find("tbody", recursive=False)

            if not tbody:
                continue

            headers = thead.find_all("th") if thead else []

            left_team = ""
            right_team = ""

            # Identify team names from table headers
            if len(headers) >= 4:
                left_team = headers[1].get_text(" ", strip=True)
                right_team = headers[3].get_text(" ", strip=True)

            # Process table rows
            for row_number, row in enumerate(
                tbody.find_all("tr", recursive=False), start=1
            ):

                cells = row.find_all("td", recursive=False)

                if len(cells) < 2:
                    continue

                clock = cells[0].get_text(" ", strip=True)

                team = ""
                player = ""
                event_text = ""
                score = ""

                # Standard four-column play rows
                if len(cells) >= 4:

                    home_cell = cells[1]
                    score_cell = cells[2]
                    away_cell = cells[3]

                    home_event = home_cell.get_text(" ", strip=True)
                    away_event = away_cell.get_text(" ", strip=True)

                    score = score_cell.get_text(" ", strip=True)

                    if home_event:
                        team = left_team
                        event_cell = home_cell

                    elif away_event:
                        team = right_team
                        event_cell = away_cell

                    else:
                        event_cell = None

                # Game marker or alternate row structure
                else:
                    event_cell = cells[1]

                if event_cell:
                    event_text = event_cell.get_text(" ", strip=True)

                    bold = event_cell.find("b")

                    if bold:
                        player = bold.get_text(" ", strip=True).rstrip(",")

                if player:
                    row_type = "player_event"
                elif event_text:
                    row_type = "game_marker"
                else:
                    row_type = "other"

                records.append({
                    "game_id": GAME_ID,
                    "period": period,
                    "row_number": row_number,
                    "clock_raw": clock,
                    "left_team": left_team,
                    "right_team": right_team,
                    "team": team,
                    "player": player,
                    "event_text": event_text,
                    "score": score,
                    "row_type": row_type
                })



    # --------------------------------------------------
    # EXPORT
    # --------------------------------------------------

    if not any(record["team"] and (record["event_text"] or record.get("source_shot_type"))
               for record in records):
        parser.exit(1, f"No NCAA play-by-play found for game {GAME_ID}. Check the HTML or pass a saved page with --input.\n")

    if not args.season_batch:
        game_dir.mkdir(parents=True, exist_ok=True)
    if input_path is None:
        temporary_path = cache_path.with_suffix(".html.tmp")
        temporary_path.write_text(html, encoding="utf-8")
        temporary_path.replace(cache_path)
        print(f"Raw HTML saved to {cache_path}")

    df = pd.DataFrame(records)

    # Add numeric period
    period_labels = " ".join(df["period"].dropna().astype(str)).lower()

    base_periods = 2 if re.search(r"\bhalf\b", period_labels) else 4

    df["period_number"] = df["period"].apply(
        lambda period: get_period_number(period, base_periods)
    )

    # Convert original NCAA clock into seconds remaining
    df["clock_seconds_remaining"] = df["clock_raw"].apply(
        clock_to_seconds
    )

    # Classify each event
    df["event_type"] = df.apply(
        lambda row: classify_event(
            row["event_text"],
            row["row_type"]
        ),
        axis=1
    )

    if "source_shot_type" in df:
        df["event_type"] = df["source_shot_type"].combine_first(df["event_type"])

    # ==========================================
    # FOUL ANALYSIS
    # ==========================================

    # Keep all foul-related records, including both
    # the player committing the foul and the player
    # drawing the foul.
    foul_events = df[
        df["event_type"].isin(["foul_committed", "foul_drawn"])
    ].copy()


    # Identify the type of foul committed.
    def classify_foul_subtype(event_text):
        text = event_text.lower()

        if "flagrant" in text:
            return "flagrant"
        if "technical" in text:
            return "technical"
        if "offensive" in text:
            return "offensive"
        if "shooting" in text:
            return "shooting"
        if "personal" in text:
            return "personal"

        return "other"


    # Add subtype only to committed fouls.
    foul_events["foul_subtype"] = foul_events.apply(
        lambda row: (
            classify_foul_subtype(row["event_text"])
            if row["event_type"] == "foul_committed"
            else None
        ),
        axis=1
    )


    # Only count committed fouls when calculating
    # actual foul totals.
    committed_fouls = foul_events[
        foul_events["event_type"] == "foul_committed"
    ].copy()

    drawn_fouls = foul_events[
        foul_events["event_type"] == "foul_drawn"
    ].copy()


    # ==========================================
    # PLAYER FOUL TOTALS
    # ==========================================

    player_fouls = (
        committed_fouls
        .groupby(["team", "player"], as_index=False)
        .agg(
            fouls_committed=("event_type", "count"),
            shooting_fouls=("foul_subtype",
                            lambda x: (x == "shooting").sum()),
            offensive_fouls=("foul_subtype",
                             lambda x: (x == "offensive").sum()),
            personal_fouls=("foul_subtype",
                            lambda x: (x == "personal").sum())
        )
        .sort_values(
            ["team", "fouls_committed"],
            ascending=[True, False]
        )
    )


    # ==========================================
    # TEAM FOUL TOTALS
    # ==========================================

    team_fouls = (
        committed_fouls
        .groupby("team", as_index=False)
        .agg(
            fouls_committed=("event_type", "count"),
            shooting_fouls=("foul_subtype",
                            lambda x: (x == "shooting").sum()),
            offensive_fouls=("foul_subtype",
                             lambda x: (x == "offensive").sum()),
            personal_fouls=("foul_subtype",
                            lambda x: (x == "personal").sum())
        )
    )


    # ==========================================
    # FOUL OUTPUT FILES
    # ==========================================

    if not args.season_batch:
        foul_events.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_foul_events.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        player_fouls.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_player_fouls.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        team_fouls.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_team_fouls.csv"),
            index=False,
            encoding="utf-8-sig"
        )


    # ==========================================
    # FREE THROW ANALYSIS
    # ==========================================

    import numpy as np

    free_throw_events = df[
        df["event_type"] == "free_throw"
    ].copy()

    # Extract attempt number and total attempts.
    free_throw_events["ft_attempt_number"] = (
        free_throw_events["event_text"]
        .str.extract(r"freethrow\s+(\d+)of")[0]
        .astype("Int64")
    )

    free_throw_events["ft_total_attempts"] = (
        free_throw_events["event_text"]
        .str.extract(r"freethrow\s+\d+of(\d+)")[0]
        .astype("Int64")
    )

    # Identify whether the shot was made or missed.
    free_throw_events["ft_result"] = np.select(
        [
            free_throw_events["event_text"].str.contains(
                r"\bmade\b", case=False, na=False
            ),
            free_throw_events["event_text"].str.contains(
                r"\bmissed\b", case=False, na=False
            )
        ],
        ["made", "missed"],
        default="unknown"
    )
    if "source_shot_result" in free_throw_events:
        free_throw_events["ft_result"] = free_throw_events["source_shot_result"].combine_first(
            free_throw_events["ft_result"]
        )

    # Identify special free-throw situations.
    free_throw_events["ft_fastbreak"] = (
        free_throw_events["event_text"].str.contains(
            "fastbreak", case=False, na=False
        )
    )

    free_throw_events["ft_second_chance"] = (
        free_throw_events["event_text"].str.contains(
            "2ndchance", case=False, na=False
        )
    )

    free_throw_events["ft_from_turnover"] = (
        free_throw_events["event_text"].str.contains(
            "fromturnover", case=False, na=False
        )
    )

    # ==========================================
    # PLAYER FREE THROW TOTALS
    # ==========================================

    valid_free_throws = free_throw_events[
        free_throw_events["ft_result"].isin(["made", "missed"])
    ].copy()
    # Empty groups must preserve numeric count columns, even with Arrow strings.
    valid_free_throws["ft_made"] = valid_free_throws["ft_result"].eq("made").astype(int)
    valid_free_throws["ft_missed"] = valid_free_throws["ft_result"].eq("missed").astype(int)

    player_free_throws = (
        valid_free_throws
        .groupby(["team", "player"], as_index=False)
        .agg(
            ft_attempts=("ft_result", "count"),
            ft_made=("ft_made", "sum"),
            ft_missed=("ft_missed", "sum")
        )
    )

    player_free_throws["ft_percentage"] = (
        player_free_throws["ft_made"]
        / player_free_throws["ft_attempts"]
        * 100
    ).round(1)

    player_free_throws = player_free_throws.sort_values(
        ["team", "ft_attempts"],
        ascending=[True, False]
    )

    # ==========================================
    # TEAM FREE THROW TOTALS
    # ==========================================

    team_free_throws = (
        valid_free_throws
        .groupby("team", as_index=False)
        .agg(
            ft_attempts=("ft_result", "count"),
            ft_made=("ft_made", "sum"),
            ft_missed=("ft_missed", "sum")
        )
    )

    team_free_throws["ft_percentage"] = (
        team_free_throws["ft_made"]
        / team_free_throws["ft_attempts"]
        * 100
    ).round(1)

    # ==========================================
    # FREE THROW OUTPUT FILES
    # ==========================================

    if not args.season_batch:
        free_throw_events.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_free_throw_events.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        player_free_throws.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_player_free_throws.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        team_free_throws.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_team_free_throws.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    # ==========================================
    # REBOUND ANALYSIS
    # ==========================================

    rebound_events = df[
        df["event_type"] == "rebound"
    ].copy()

    # Identify offensive vs. defensive rebounds.
    rebound_events["rebound_type"] = (
        rebound_events["event_text"]
        .str.extract(r"rebound\s+(offensive|defensive)", flags=2)[0]
        .str.lower()
    )

    # Identify whether the rebound belongs to a player or the team.
    rebound_events["rebound_credit_type"] = np.where(
        rebound_events["player"].str.lower() == "team",
        "team",
        "player"
    )

    # Identify dead-ball rebounds.
    rebound_events["rebound_deadball"] = (
        rebound_events["event_text"]
        .str.contains("deadball", case=False, na=False)
    )

    # ==========================================
    # PLAYER REBOUND TOTALS
    # ==========================================

    player_rebounds = (
        rebound_events[
            (rebound_events["rebound_credit_type"] == "player")
            & (rebound_events["rebound_type"].isin(["offensive", "defensive"]))
        ]
        .groupby(["team", "player"], as_index=False)
        .agg(
            offensive_rebounds=(
                "rebound_type",
                lambda x: (x == "offensive").sum()
            ),
            defensive_rebounds=(
                "rebound_type",
                lambda x: (x == "defensive").sum()
            )
        )
    )

    player_rebounds["total_rebounds"] = (
        player_rebounds["offensive_rebounds"]
        + player_rebounds["defensive_rebounds"]
    )

    player_rebounds = player_rebounds.sort_values(
        ["team", "total_rebounds", "offensive_rebounds"],
        ascending=[True, False, False]
    )

    # ==========================================
    # TEAM REBOUND TOTALS
    # ==========================================

    # Exclude dead-ball team rebound markers.
    valid_team_rebounds = rebound_events[
        ~(
            (rebound_events["rebound_credit_type"] == "team")
            & (rebound_events["rebound_deadball"])
        )
    ].copy()

    team_rebounds = (
        valid_team_rebounds[
            valid_team_rebounds["rebound_type"].isin(
                ["offensive", "defensive"]
            )
        ]
        .groupby("team", as_index=False)
        .agg(
            offensive_rebounds=(
                "rebound_type",
                lambda x: (x == "offensive").sum()
            ),
            defensive_rebounds=(
                "rebound_type",
                lambda x: (x == "defensive").sum()
            ),
            player_offensive_rebounds=(
                "rebound_type",
                lambda x: (
                    (x == "offensive")
                    & (
                        valid_team_rebounds.loc[
                            x.index, "rebound_credit_type"
                        ] == "player"
                    )
                ).sum()
            ),
            player_defensive_rebounds=(
                "rebound_type",
                lambda x: (
                    (x == "defensive")
                    & (
                        valid_team_rebounds.loc[
                            x.index, "rebound_credit_type"
                        ] == "player"
                    )
                ).sum()
            ),
            team_offensive_rebounds=(
                "rebound_type",
                lambda x: (
                    (x == "offensive")
                    & (
                        valid_team_rebounds.loc[
                            x.index, "rebound_credit_type"
                        ] == "team"
                    )
                ).sum()
            ),
            team_defensive_rebounds=(
                "rebound_type",
                lambda x: (
                    (x == "defensive")
                    & (
                        valid_team_rebounds.loc[
                            x.index, "rebound_credit_type"
                        ] == "team"
                    )
                ).sum()
            )
        )
    )

    team_rebounds["total_rebounds"] = (
        team_rebounds["offensive_rebounds"]
        + team_rebounds["defensive_rebounds"]
    )

    # ==========================================
    # REBOUND OUTPUT FILES
    # ==========================================

    if not args.season_batch:
        rebound_events.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_rebound_events.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        player_rebounds.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_player_rebounds.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        team_rebounds.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_team_rebounds.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    # ==========================================
    # ASSIST ANALYSIS
    # ==========================================

    assist_events = df[
        df["event_type"] == "assist"
    ].copy()

    # ==========================================
    # PLAYER ASSIST TOTALS
    # ==========================================

    player_assists = (
        assist_events
        .groupby(["team", "player"], as_index=False)
        .agg(
            assists=("event_type", "count")
        )
    )

    player_assists = player_assists.sort_values(
        ["team", "assists"],
        ascending=[True, False]
    )

    # ==========================================
    # TEAM ASSIST TOTALS
    # ==========================================

    team_assists = (
        assist_events
        .groupby("team", as_index=False)
        .agg(
            assists=("event_type", "count")
        )
    )

    # ==========================================
    # ASSIST OUTPUT FILES
    # ==========================================

    if not args.season_batch:
        assist_events.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_assist_events.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        player_assists.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_player_assists.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        team_assists.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_team_assists.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    # ==========================================
    # FIELD GOAL ANALYSIS
    # ==========================================

    field_goal_events = df[
        df["event_type"].isin([
            "two_point_shot",
            "three_point_shot"
        ])
    ].copy()

    # Identify shot value.
    field_goal_events["shot_value"] = np.where(
        field_goal_events["event_type"] == "three_point_shot",
        3,
        2
    )

    # Identify shot outcome.
    field_goal_events["shot_result"] = np.select(
        [
            field_goal_events["event_text"].str.contains(
                r"\bmade\b", case=False, na=False
            ),
            field_goal_events["event_text"].str.contains(
                r"\bmissed\b", case=False, na=False
            )
        ],
        ["made", "missed"],
        default="unknown"
    )
    if "source_shot_result" in field_goal_events:
        field_goal_events["shot_result"] = field_goal_events["source_shot_result"].combine_first(
            field_goal_events["shot_result"]
        )

    # Identify special shot situations.
    field_goal_events["shot_fastbreak"] = (
        field_goal_events["event_text"].str.contains(
            "fastbreak", case=False, na=False
        )
    )

    field_goal_events["shot_second_chance"] = (
        field_goal_events["event_text"].str.contains(
            "2ndchance", case=False, na=False
        )
    )

    field_goal_events["shot_from_turnover"] = (
        field_goal_events["event_text"].str.contains(
            "fromturnover", case=False, na=False
        )
    )

    field_goal_events["shot_in_paint"] = (
        field_goal_events["event_text"].str.contains(
            "pointsinthepaint", case=False, na=False
        )
    )

    field_goal_events["shot_blocked"] = (
        field_goal_events["event_text"].str.contains(
            "blocked", case=False, na=False
        )
    )

    # ==========================================
    # PLAYER FIELD GOAL TOTALS
    # ==========================================

    valid_shots = field_goal_events[
        field_goal_events["shot_result"].isin(["made", "missed"])
    ].copy()

    if sportsdataverse_input and valid_shots.empty and valid_free_throws.empty:
        raise ValueError(
            f"Contest {GAME_ID} has no recognized field-goal or free-throw attempts "
            "in the SportsDataverse feed. Excluding it from the ratings."
        )

    made = valid_shots["shot_result"].eq("made")
    valid_shots["fgm"] = made.astype(int)
    for shot_value in (2, 3):
        attempted = valid_shots["shot_value"].eq(shot_value)
        valid_shots[f"fg{shot_value}a"] = attempted.astype(int)
        valid_shots[f"fg{shot_value}m"] = (attempted & made).astype(int)

    player_field_goals = (
        valid_shots
        .groupby(["team", "player"], as_index=False)
        .agg(
            fga=("shot_result", "count"),
            fgm=("fgm", "sum"),
            fg3a=("fg3a", "sum"),
            fg3m=("fg3m", "sum"),
            fg2a=("fg2a", "sum"),
            fg2m=("fg2m", "sum")
        )
    )

    player_field_goals["fg_percentage"] = (
        player_field_goals["fgm"] / player_field_goals["fga"] * 100
    ).round(1)

    player_field_goals["fg2_percentage"] = (
        player_field_goals["fg2m"] / player_field_goals["fg2a"] * 100
    ).round(1)

    player_field_goals["fg3_percentage"] = (
        player_field_goals["fg3m"] / player_field_goals["fg3a"] * 100
    ).round(1)

    player_field_goals = player_field_goals.sort_values(
        ["team", "fgm", "fga"],
        ascending=[True, False, False]
    )

    # ==========================================
    # TEAM FIELD GOAL TOTALS
    # ==========================================

    team_field_goals = (
        valid_shots
        .groupby("team", as_index=False)
        .agg(
            fga=("shot_result", "count"),
            fgm=("fgm", "sum"),
            fg3a=("fg3a", "sum"),
            fg3m=("fg3m", "sum"),
            fg2a=("fg2a", "sum"),
            fg2m=("fg2m", "sum")
        )
    )

    team_field_goals["fg_percentage"] = (
        team_field_goals["fgm"] / team_field_goals["fga"] * 100
    ).round(1)

    team_field_goals["fg2_percentage"] = (
        team_field_goals["fg2m"] / team_field_goals["fg2a"] * 100
    ).round(1)

    team_field_goals["fg3_percentage"] = (
        team_field_goals["fg3m"] / team_field_goals["fg3a"] * 100
    ).round(1)

    # ==========================================
    # FIELD GOAL OUTPUT FILES
    # ==========================================

    if not args.season_batch:
        field_goal_events.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_field_goal_events.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        player_field_goals.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_player_field_goals.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        team_field_goals.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_team_field_goals.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    # ==========================================
    # TURNOVER ANALYSIS
    # ==========================================

    turnover_events = df[
        df["event_type"] == "turnover"
    ].copy()

    # Identify whether the turnover is credited to a player or team.
    turnover_events["turnover_credit_type"] = np.where(
        turnover_events["player"].str.lower() == "team",
        "team",
        "player"
    )

    # Classify turnover type.
    turnover_text = turnover_events["event_text"].str.lower()

    turnover_events["turnover_type"] = np.select(
        [
            turnover_text.str.contains("badpass", na=False),
            turnover_text.str.contains("lostball", na=False),
            turnover_text.str.contains("offensive", na=False),
            turnover_text.str.contains("travel", na=False),
            turnover_text.str.contains("dribbling", na=False),
            turnover_text.str.contains("10sec", na=False)
        ],
        [
            "bad_pass",
            "lost_ball",
            "offensive",
            "travel",
            "dribbling",
            "10_second_violation"
        ],
        default="other"
    )

    # ==========================================
    # PLAYER TURNOVER TOTALS
    # ==========================================

    player_turnover_events = turnover_events[
        turnover_events["turnover_credit_type"] == "player"
    ].copy()

    player_turnovers = (
        player_turnover_events
        .groupby(["team", "player"], as_index=False)
        .agg(
            turnovers=("turnover_type", "count"),
            bad_passes=("turnover_type", lambda x: (x == "bad_pass").sum()),
            lost_balls=("turnover_type", lambda x: (x == "lost_ball").sum()),
            offensive_turnovers=("turnover_type", lambda x: (x == "offensive").sum()),
            travels=("turnover_type", lambda x: (x == "travel").sum()),
            dribbling_violations=("turnover_type", lambda x: (x == "dribbling").sum()),
            other_turnovers=("turnover_type", lambda x: (x == "other").sum())
        )
    )

    player_turnovers = player_turnovers.sort_values(
        ["team", "turnovers"],
        ascending=[True, False]
    )

    # ==========================================
    # TEAM TURNOVER TOTALS
    # ==========================================

    team_turnovers = (
        turnover_events
        .groupby("team", as_index=False)
        .agg(
            total_turnovers=("turnover_type", "count"),
            player_turnovers=("turnover_credit_type", lambda x: (x == "player").sum()),
            team_credited_turnovers=("turnover_credit_type", lambda x: (x == "team").sum()),
            bad_passes=("turnover_type", lambda x: (x == "bad_pass").sum()),
            lost_balls=("turnover_type", lambda x: (x == "lost_ball").sum()),
            offensive_turnovers=("turnover_type", lambda x: (x == "offensive").sum()),
            travels=("turnover_type", lambda x: (x == "travel").sum()),
            dribbling_violations=("turnover_type", lambda x: (x == "dribbling").sum()),
            other_turnovers=("turnover_type", lambda x: (x == "other").sum())
        )
    )

    # ==========================================
    # OUTPUT FILES
    # ==========================================

    if not args.season_batch:
        turnover_events.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_turnover_events.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        player_turnovers.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_player_turnovers.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        team_turnovers.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_team_turnovers.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    # ==========================================
    # STEALS AND BLOCKS ANALYSIS
    # ==========================================

    # Preserve raw event records.
    steal_events = df[
        df["event_type"] == "steal"
    ].copy()

    block_events = df[
        df["event_type"] == "block"
    ].copy()

    # ==========================================
    # PLAYER STEALS
    # ==========================================

    player_steals = (
        steal_events
        .groupby(["team", "player"], as_index=False)
        .agg(
            steals=("player", "count")
        )
    )

    # ==========================================
    # PLAYER BLOCKS
    # ==========================================

    player_blocks = (
        block_events
        .groupby(["team", "player"], as_index=False)
        .agg(
            blocks=("player", "count")
        )
    )

    # Combine player defensive statistics.
    player_defense = pd.merge(
        player_steals,
        player_blocks,
        on=["team", "player"],
        how="outer"
    )

    player_defense[["steals", "blocks"]] = (
        player_defense[["steals", "blocks"]]
        .fillna(0)
        .astype(int)
    )

    player_defense = player_defense.sort_values(
        ["team", "steals", "blocks"],
        ascending=[True, False, False]
    )

    # ==========================================
    # TEAM DEFENSIVE TOTALS
    # ==========================================

    team_steals = (
        steal_events
        .groupby("team", as_index=False)
        .agg(steals=("player", "count"))
    )

    team_blocks = (
        block_events
        .groupby("team", as_index=False)
        .agg(blocks=("player", "count"))
    )

    team_defense = pd.merge(
        team_steals,
        team_blocks,
        on="team",
        how="outer"
    )

    team_defense[["steals", "blocks"]] = (
        team_defense[["steals", "blocks"]]
        .fillna(0)
        .astype(int)
    )


    # ==========================================
    # OUTPUT FILES
    # ==========================================

    if not args.season_batch:
        steal_events.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_steal_events.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        block_events.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_block_events.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        player_defense.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_player_defense.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    if not args.season_batch:
        team_defense.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_team_defense.csv"),
            index=False,
            encoding="utf-8-sig"
        )



    # ==========================================
    # PLAYER MINUTES FUNCTIONS
    # ==========================================

    def get_substitution_events(df):
        """
        Extract and organize all substitution records.
        """

        substitutions = df[
            df["event_type"] == "substitution"
        ].copy()

        substitutions = substitutions.sort_values(
            ["period_number", "clock_seconds_remaining", "row_number"],
            ascending=[True, False, True]
        )

        substitutions["substitution_action"] = (
            substitutions["event_text"].str.extract(
                r"(?i)\b(?:substitution|subbing)\s+(in|out)\b", expand=False
            ).str.lower()
        )

        return substitutions


    def period_opening_evidence(df, team, period_number, period_subs):
        """Identify players known to be on court or on the bench at the opening."""
        first_subs = period_subs.drop_duplicates("player").set_index("player")
        on_court = set(first_subs.index[first_subs["substitution_action"].eq("out")])
        bench = set(first_subs.index[first_subs["substitution_action"].eq("in")])
        plays = df[
            df["period_number"].eq(period_number) & df["team"].eq(team) &
            df["clock_seconds_remaining"].notna() &
            df["event_type"].isin({
                "jump_ball", "two_point_shot", "three_point_shot", "free_throw",
                "assist", "steal", "block", "turnover", "rebound"
            }) & df["player"].fillna("").ne("") & df["player"].ne("Team")
        ]
        for play in plays.itertuples():
            if play.player not in first_subs.index or (
                play.clock_seconds_remaining > first_subs.at[play.player, "clock_seconds_remaining"]
            ):
                on_court.add(play.player)
        return on_court, bench


    def infer_starting_lineups(df, substitutions):
        """
        Automatically infer starting lineups.

        First substitution action:
            out = starter
            in  = bench player

        Prefer a complete lineup supported by first-period events.
        Otherwise, use first actions and players with no substitutions.

        Returns starting lineups and diagnostics.
        """

        all_players = (
            df[
                (df["row_type"] != "game_marker") &
                df["team"].fillna("").ne("") &
                df["player"].fillna("").ne("") &
                (df["player"] != "Team")
            ][["team", "player"]]
            .drop_duplicates()
        )

        starting_lineups = {}
        diagnostics = []

        for team in all_players["team"].unique():

            team_subs = substitutions[
                substitutions["team"] == team
            ].copy()

            team_players = set(
                all_players.loc[
                    all_players["team"] == team,
                    "player"
                ]
            )

            first_actions = (
                team_subs
                .drop_duplicates(
                    subset=["player"],
                    keep="first"
                )
            )

            starters = set(
                first_actions.loc[
                    first_actions["substitution_action"] == "out",
                    "player"
                ]
            )

            bench_players = set(
                first_actions.loc[
                    first_actions["substitution_action"] == "in",
                    "player"
                ]
            )

            players_without_subs = (
                team_players - starters - bench_players
            )

            opening_players, opening_bench = period_opening_evidence(
                df, team, 1, team_subs[team_subs["period_number"].eq(1)]
            )
            if len(opening_players) == 5 and not opening_players & opening_bench:
                starter_candidates = opening_players
            else:
                starter_candidates = starters | players_without_subs

            if (len(starter_candidates) == 5 and opening_players <= starter_candidates
                    and not starter_candidates & opening_bench):
                status = "PASS"
                starting_lineups[team] = sorted(
                    starter_candidates
                )
            else:
                status = "REVIEW"

            diagnostics.append({
                "team": team,
                "first_action_out": len(starters),
                "first_action_in": len(bench_players),
                "no_substitution_records": len(players_without_subs),
                "starter_candidates": len(starter_candidates),
                "status": status,
                "candidate_players": sorted(starter_candidates)
            })

        return starting_lineups, pd.DataFrame(
            diagnostics,
            columns=["team", "first_action_out", "first_action_in",
                     "no_substitution_records", "starter_candidates", "status",
                     "candidate_players"]
        )


    def reconstruct_player_minutes(
        df,
        substitutions,
        starting_lineups,
        regulation_period_seconds=None,
        overtime_period_seconds=300
    ):
        """
        Reconstruct player seconds and minutes from substitutions.

        Simultaneous substitutions are processed together.
        Period openings use an inferred lineup when supported by the feed.
        Otherwise, the previous lineup carries over.
        """

        player_seconds = {}
        lineup_errors = []
        lineup_history = []

        periods = sorted(
            df["period_number"].dropna().astype(int).unique()
        )

        period_labels = " ".join(
            df["period"].dropna().astype(str)
        ).lower()

        regulation_period_count = 2 if re.search(r"\bhalf\b", period_labels) else 4
        if regulation_period_seconds is None:
            regulation_period_seconds = 2400 // regulation_period_count

        for team, starters in starting_lineups.items():

            active_players = set(starters)

            for player in starters:
                player_seconds[(team, player)] = 0.0

            team_subs = substitutions[
                substitutions["team"] == team
            ].copy()

            for period_number in periods:

                period_length = (
                    regulation_period_seconds
                    if period_number <= regulation_period_count
                    else overtime_period_seconds
                )

                period_subs = team_subs[
                    team_subs["period_number"] == period_number
                ].sort_values(
                    ["clock_seconds_remaining", "row_number"],
                    ascending=[False, True]
                )

                if period_number != 1:
                    on_court, bench = period_opening_evidence(df, team, period_number, period_subs)
                    if len(on_court) == 5 and not on_court & bench:
                        active_players = on_court
                        source = "period evidence"
                    else:
                        source = "carryover"
                        if not on_court <= active_players or active_players & bench:
                            lineup_errors.append({
                                "team": team, "period": period_number, "clock": period_length,
                                "error": "Carryover conflicts with opening lineup evidence"
                            })
                else:
                    source = "inferred starters"

                lineup_history.append({
                    "team": team, "period": period_number, "clock": period_length,
                    "event_row": -1, "active_players": sorted(active_players), "source": source
                })
                previous_clock = float(period_length)

                for clock, group in period_subs.groupby("clock_seconds_remaining", sort=False):
                    clock = float(clock)
                    elapsed = previous_clock - clock
                    for player in active_players:
                        key = (team, player)
                        player_seconds[key] = player_seconds.get(key, 0.0) + elapsed

                    # A feed can list a same-clock exit and return in reverse.
                    # Require later play and a subsequent exit before retaining
                    # a player whose first action would otherwise be invalid.
                    retained_players = []
                    for player, player_group in group.groupby("player", sort=False):
                        actions = player_group["substitution_action"].tolist()
                        if player not in active_players or actions != ["in", "out"]:
                            continue
                        later_subs = period_subs[
                            period_subs["player"].eq(player) &
                            period_subs["clock_seconds_remaining"].lt(clock)
                        ]
                        if later_subs.empty:
                            continue
                        next_clock = later_subs["clock_seconds_remaining"].iloc[0]
                        next_actions = later_subs.loc[
                            later_subs["clock_seconds_remaining"].eq(next_clock),
                            "substitution_action"
                        ]
                        if not next_actions.eq("out").all():
                            continue
                        has_later_play = (
                            df["period_number"].eq(period_number) & df["team"].eq(team) &
                            df["player"].eq(player) &
                            df["clock_seconds_remaining"].between(next_clock, clock, inclusive="neither") &
                            df["event_type"].isin({
                                "two_point_shot", "three_point_shot", "assist",
                                "steal", "block", "rebound", "turnover"
                            })
                        ).any()
                        if has_later_play:
                            retained_players.append(player)

                    # Apply actions in feed order, collapsing repeated identical
                    # actions for a player at this clock. Only the final lineup
                    # at this clock receives elapsed time.
                    last_action = {}
                    for row in group.itertuples():
                        player = row.player
                        action = row.substitution_action
                        if player in retained_players or last_action.get(player) == action:
                            continue
                        last_action[player] = action
                        if (player in active_players) == (action == "in"):
                            state = "already active" if action == "in" else "not active"
                            lineup_errors.append({
                                "team": team, "period": period_number, "clock": clock,
                                "error": f"{player} subbed {action} but was {state}"
                            })
                        if action == "in":
                            active_players.add(player)
                            player_seconds.setdefault((team, player), 0.0)
                        else:
                            active_players.discard(player)

                    if len(active_players) != 5:
                        lineup_errors.append({
                            "team": team,
                            "period": period_number,
                            "clock": clock,
                            "error": f"Expected 5 players, found {len(active_players)}"
                        })

                    lineup_history.append({
                        "team": team,
                        "period": period_number,
                        "clock": clock,
                        "event_row": int(group["row_number"].max()),
                        "active_players": sorted(active_players), "source": "substitution",
                        "retained_after_reversed_pair": ", ".join(retained_players)
                    })

                    previous_clock = clock

                # Credit time through end of period
                for player in active_players:
                    player_seconds[(team, player)] = (
                        player_seconds.get((team, player), 0.0)
                        + previous_clock
                    )

                if len(active_players) != 5:
                    lineup_errors.append({
                        "team": team,
                        "period": period_number,
                        "clock": 0,
                        "error": f"Period ended with {len(active_players)} players"
                    })

        player_minutes = pd.DataFrame([
            {
                "team": team,
                "player": player,
                "seconds_played": seconds,
                "minutes_played": seconds / 60
            }
            for (team, player), seconds in player_seconds.items()
        ], columns=["team", "player", "seconds_played", "minutes_played"])

        player_minutes = player_minutes.sort_values(
            ["team", "minutes_played"],
            ascending=[True, False]
        ).reset_index(drop=True)

        return player_minutes, lineup_errors, lineup_history



    def validate_player_minutes(
        player_minutes,
        lineup_errors,
        regulation_period_count,
        periods_played,
        regulation_period_seconds=None,
        overtime_period_seconds=300,
        teams=None
    ):
        """
        Validate total player-minutes and lineup reconstruction.
        """

        if regulation_period_seconds is None:
            regulation_period_seconds = 2400 // regulation_period_count

        game_seconds = (
            regulation_period_seconds * regulation_period_count
            + overtime_period_seconds * max(
                periods_played - regulation_period_count, 0
            )
        )

        expected_team_seconds = game_seconds * 5

        team_validation = (
            player_minutes
            .groupby("team", as_index=False)
            .agg(
                total_seconds=("seconds_played", "sum"),
                players=("player", "count")
            )
        )

        if teams is not None:
            team_validation = team_validation.set_index("team").reindex(teams).reset_index()
        team_validation["expected_seconds"] = expected_team_seconds
        team_validation["seconds_delta"] = team_validation["total_seconds"] - expected_team_seconds

        team_validation["total_minutes"] = (
            team_validation["total_seconds"] / 60
        )

        team_validation["validation"] = np.where(
            np.isclose(
                team_validation["total_seconds"].to_numpy(dtype=float),
                expected_team_seconds,
                rtol=0,
                atol=0.01
            ),
            "PASS",
            "FAIL"
        )

        lineup_validation = (
            "PASS" if len(lineup_errors) == 0 else "FAIL"
        )

        return team_validation, lineup_validation



    def merge_player_minutes(player_box_score, player_minutes):
        """
        Merge reconstructed minutes into the master player box score.
        """

        result = player_box_score.merge(
            player_minutes[
                [
                    "team",
                    "player",
                    "seconds_played",
                    "minutes_played"
                ]
            ],
            on=["team", "player"],
            how="left",
            validate="one_to_one"
        )

        return result


    def build_player_minutes(df, player_box_score=None):
        """
        Run the complete automatic player minutes workflow.
        """

        substitutions = get_substitution_events(df)
        period_labels = " ".join(df["period"].dropna().unique()).lower()
        regulation_period_count = 2 if re.search(r"\bhalf\b", period_labels) else 4
        period_lengths = np.where(
            substitutions["period_number"].le(regulation_period_count),
            2400 // regulation_period_count, 300
        )
        valid = (
            substitutions["substitution_action"].notna() &
            substitutions["period_number"].notna() &
            substitutions["clock_seconds_remaining"].ge(0) &
            substitutions["clock_seconds_remaining"].le(period_lengths) &
            substitutions["team"].fillna("").ne("") &
            substitutions["player"].fillna("").ne("") &
            substitutions["player"].ne("Team")
        )
        usable_subs = substitutions.loc[valid]
        starting_lineups, lineup_diagnostics = infer_starting_lineups(df, usable_subs)
        player_minutes, lineup_errors, lineup_history = reconstruct_player_minutes(
            df, usable_subs, starting_lineups
        )

        for row in substitutions.loc[~valid].itertuples():
            lineup_errors.append({
                "team": row.team, "period": row.period, "clock": row.clock_seconds_remaining,
                "error": f"Invalid substitution at row {row.row_number}: {row.event_text}"
            })

        teams = sorted({team for column in ("team", "left_team", "right_team")
                        for team in df[column].dropna() if team})
        for team in teams:
            if team not in starting_lineups:
                lineup_errors.append({
                    "team": team, "error": "Could not identify five starting players"
                })

        period_numbers = set(df["period_number"].dropna().astype(int))
        periods_played = max(period_numbers, default=regulation_period_count)
        expected_periods = set(range(1, max(periods_played, regulation_period_count) + 1))
        missing_periods = expected_periods - period_numbers
        if missing_periods:
            lineup_errors.append({"error": f"Missing periods: {sorted(missing_periods)}"})
        for period in df.loc[df["period_number"].isna(), "period"].unique():
            lineup_errors.append({"period": period, "error": "Unrecognized period label"})

        team_validation, lineup_validation = validate_player_minutes(
            player_minutes, lineup_errors, regulation_period_count, periods_played, teams=teams
        )

        if player_box_score is not None:
            player_box_score = merge_player_minutes(
                player_box_score,
                player_minutes
            )

        return {
            "substitutions": substitutions,
            "starting_lineups": starting_lineups,
            "lineup_diagnostics": lineup_diagnostics,
            "player_minutes": player_minutes,
            "lineup_errors": lineup_errors,
            "lineup_history": lineup_history,
            "team_validation": team_validation,
            "lineup_validation": lineup_validation,
            "player_box_score": player_box_score
        }


    def compare_player_minutes(player_minutes, reference_path, tolerance):
        """Compare one game's reconstructed minutes against an independent CSV."""
        reference = pd.read_csv(reference_path, dtype=str, keep_default_na=False)
        required = {"team", "player", "official_minutes"}
        if not required <= set(reference):
            raise ValueError(f"Reference CSV requires columns: {', '.join(sorted(required))}")
        reference = reference[["team", "player", "official_minutes"]].copy()

        def reference_seconds(value):
            value = value.strip()
            if re.fullmatch(r"\d+:\d{2}", value):
                minutes, seconds = map(int, value.split(":"))
                if seconds < 60:
                    return minutes * 60 + seconds
            elif re.fullmatch(r"\d+(?:\.\d+)?", value):
                seconds = float(value) * 60
                if np.isfinite(seconds):
                    return seconds
            raise ValueError(f"Invalid official_minutes value: {value!r}. Use MM:SS or decimal minutes.")

        reference["official_seconds"] = reference["official_minutes"].map(reference_seconds)
        parsed = player_minutes[["team", "player", "seconds_played"]].copy()
        keys = ["team_key", "player_key"]
        for frame in (parsed, reference):
            for name, key in zip(("team", "player"), keys):
                frame[key] = frame[name].map(
                    lambda value: " ".join(unicodedata.normalize("NFKC", value).casefold().split())
                )
            if frame[keys].eq("").any().any() or frame.duplicated(keys).any():
                raise ValueError("Minutes comparison requires unique, nonblank team/player pairs.")

        comparison = parsed.merge(reference, on=keys, how="outer", indicator=True,
                                  suffixes=("", "_official"), validate="one_to_one")
        for name in ("team", "player"):
            comparison[name] = comparison[name].fillna(comparison[f"{name}_official"])
        comparison["delta_seconds"] = comparison["seconds_played"] - comparison["official_seconds"]
        comparison["absolute_error_seconds"] = comparison["delta_seconds"].abs()
        comparison["status"] = np.select(
            [comparison["_merge"].eq("right_only"), comparison["_merge"].eq("left_only"),
             comparison["absolute_error_seconds"].le(tolerance + 1e-8)],
            ["official_only", "parsed_only", "within_tolerance"], default="outside_tolerance"
        )
        return comparison.sort_values(
            ["absolute_error_seconds", "team", "player"], ascending=[False, True, True]
        )[["team", "player", "seconds_played", "official_minutes", "official_seconds",
           "delta_seconds", "absolute_error_seconds", "status"]]


    # ==========================================
    # MASTER PLAYER BOX SCORE
    # ==========================================

    # Start with field goal statistics.
    player_box_score = player_field_goals.copy()

    # Merge free throws.
    player_box_score = player_box_score.merge(
        player_free_throws,
        on=["team", "player"],
        how="outer"
    )

    # Merge rebounds.
    player_box_score = player_box_score.merge(
        player_rebounds,
        on=["team", "player"],
        how="outer"
    )

    # Merge assists.
    player_box_score = player_box_score.merge(
        player_assists,
        on=["team", "player"],
        how="outer"
    )

    # Merge turnovers.
    player_box_score = player_box_score.merge(
        player_turnovers,
        on=["team", "player"],
        how="outer"
    )

    # Merge defensive statistics.
    player_box_score = player_box_score.merge(
        player_defense,
        on=["team", "player"],
        how="outer"
    )

    # Merge fouls.
    player_box_score = player_box_score.merge(
        player_fouls,
        on=["team", "player"],
        how="outer"
    )

    fouls_drawn = (
        drawn_fouls.loc[drawn_fouls["team"].ne("") & drawn_fouls["player"].ne("Team")]
        .groupby(["team", "player"])
        .size()
        .reset_index(name="fouls_drawn")
    )

    paint_makes = (
        valid_shots.loc[
            valid_shots["shot_value"].eq(2)
            & valid_shots["shot_result"].eq("made")
            & valid_shots["shot_in_paint"]
        ]
        .groupby(["team", "player"])
        .size()
        .reset_index(name="paint_fg2m")
    )

    player_box_score = player_box_score.merge(
        fouls_drawn, on=["team", "player"], how="outer"
    ).merge(
        paint_makes, on=["team", "player"], how="left"
    )

    # Replace missing statistical values with zero.
    stat_columns = [
        column for column in player_box_score.columns
        if column not in ["team", "player"]
    ]

    player_box_score[stat_columns] = (
        player_box_score[stat_columns].fillna(0)
    )

    # Convert count statistics to integers.
    for column in stat_columns:
        if column not in [
            "fg_percentage",
            "fg2_percentage",
            "fg3_percentage",
            "ft_percentage"
        ]:
            player_box_score[column] = (
                player_box_score[column].astype(int)
            )

    # Calculate points.
    player_box_score["points"] = (
        player_box_score["fg2m"] * 2
        + player_box_score["fg3m"] * 3
        + player_box_score["ft_made"]
    )

    # Share of made two-point shots tagged as in the paint.
    player_box_score["two_point_paint_rate"] = (
        100 * player_box_score["paint_fg2m"]
        / player_box_score["fg2m"].replace(0, np.nan)
    ).round(1)

    # Calculate total rebounds if not already present.
    player_box_score["total_rebounds"] = (
        player_box_score["offensive_rebounds"]
        + player_box_score["defensive_rebounds"]
    )

    # Calculate assist-to-turnover ratio.
    player_box_score["ast_to"] = np.where(
        player_box_score["turnovers"] > 0,
        player_box_score["assists"] / player_box_score["turnovers"],
        np.nan
    ).round(2)

    # Sort by team and points.
    player_box_score = player_box_score.sort_values(
        ["team", "points"],
        ascending=[True, False]
    )

    # ==========================================
    # OUTPUT
    # ==========================================

    if not args.season_batch:
        player_box_score.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_master_player_box_score.csv"),
            index=False,
            encoding="utf-8-sig"
        )


    # ==========================================
    # TEAM BOX SCORE
    # ==========================================

    team_box_score = (
        player_box_score
        .groupby("team", as_index=False)
        .agg(
            points=("points", "sum"),
            fgm=("fgm", "sum"),
            fga=("fga", "sum"),
            fg3m=("fg3m", "sum"),
            fg3a=("fg3a", "sum"),
            ft_made=("ft_made", "sum"),
            ft_attempts=("ft_attempts", "sum"),
            assists=("assists", "sum"),
            steals=("steals", "sum"),
            blocks=("blocks", "sum"),
            fouls=("fouls_committed", "sum")
        )
    )

    # Add official team rebound totals.
    team_box_score = team_box_score.merge(
        team_rebounds[
            ["team", "offensive_rebounds",
             "defensive_rebounds", "total_rebounds"]
        ],
        on="team",
        how="left"
    )

    # Add official team turnover totals.
    team_box_score = team_box_score.merge(
        team_turnovers[
            ["team", "total_turnovers"]
        ].rename(columns={"total_turnovers": "turnovers"}),
        on="team",
        how="left"
    )

    # Arrange columns.
    team_box_score = team_box_score[
        [
            "team", "points", "fgm", "fga",
            "fg3m", "fg3a", "ft_made", "ft_attempts",
            "offensive_rebounds", "defensive_rebounds",
            "total_rebounds", "assists", "steals",
            "blocks", "turnovers", "fouls"
        ]
    ]

    if not args.season_batch:
        team_box_score.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_master_team_box_score.csv"),
            index=False,
            encoding="utf-8-sig"
        )

    # ==========================================
    # BUILD PLAYER MINUTES
    # ==========================================

    minutes_results = build_player_minutes(
        df,
        player_box_score=player_box_score
    )

    player_minutes = minutes_results["player_minutes"]

    player_box_score = minutes_results["player_box_score"]

    def calculate_player_plus_minus(play_by_play, lineup_history):
        """Estimate plus/minus from score changes and reconstructed lineups."""
        history = pd.DataFrame(lineup_history)
        totals = {}
        previous_score = {}
        teams = sorted({team for column in ["left_team", "right_team"]
                        for team in play_by_play[column].dropna() if team})
        if len(teams) != 2:
            return pd.DataFrame(columns=["team", "player", "plus_minus"])

        for row in play_by_play.sort_values(
            ["period_number", "row_number"]
        ).itertuples():
            score = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", str(row.score))
            if not score or pd.isna(row.period_number) or pd.isna(row.clock_seconds_remaining):
                continue
            current_score = tuple(map(int, score.groups()))
            if row.period_number not in previous_score:
                previous_score[row.period_number] = current_score
                continue
            last_score = previous_score[row.period_number]
            point_change = (current_score[0] - last_score[0], current_score[1] - last_score[1])
            previous_score[row.period_number] = current_score
            if point_change == (0, 0):
                continue

            for index, team in enumerate(teams):
                points_for = point_change[index]
                points_against = point_change[1 - index]
                if points_for == points_against == 0:
                    continue
                team_history = history[
                    history["team"].eq(team) & history["period"].eq(int(row.period_number)) &
                    (history["clock"].gt(row.clock_seconds_remaining) |
                     (history["clock"].eq(row.clock_seconds_remaining) &
                      history["event_row"].lt(row.row_number)))
                ]
                if team_history.empty:
                    continue
                prior_state = team_history.sort_values(
                    ["clock", "event_row"], ascending=[True, False]
                ).iloc[0]
                lineup = prior_state["active_players"]
                for player in lineup:
                    key = (team, player)
                    totals[key] = totals.get(key, 0) + points_for - points_against

        return pd.DataFrame([
            {"team": team, "player": player, "plus_minus": value}
            for (team, player), value in totals.items()
        ]).sort_values(["team", "plus_minus"], ascending=[True, False])


    if not args.season_batch:
        player_plus_minus = calculate_player_plus_minus(
            df, minutes_results["lineup_history"]
        )

    team_efficiency = team_box_score[["team", "points"]].copy()
    team_efficiency["est_possessions"] = (
        team_box_score["fga"]
        - team_box_score["offensive_rebounds"].fillna(0)
        + team_box_score["turnovers"].fillna(0)
        + 0.475 * team_box_score["ft_attempts"]
    )
    possessions = team_efficiency["est_possessions"].where(
        team_efficiency["est_possessions"].gt(0)
    )
    team_efficiency["off_eff"] = 100 * team_efficiency["points"] / possessions
    team_efficiency["def_eff"] = np.nan
    if len(team_efficiency) == 2:
        team_efficiency["def_eff"] = team_efficiency["off_eff"].to_numpy()[::-1]

    print("\nTEAM EFFICIENCY (POINTS PER 100 ESTIMATED POSSESSIONS)")
    print(team_efficiency.to_string(index=False, na_rep="—", float_format="{:.1f}".format))

    print("\nTEAM MINUTES VALIDATION")
    print(minutes_results["team_validation"].to_string(index=False))

    print("\nLINEUP VALIDATION")
    print(minutes_results["lineup_validation"])

    print("\nLINEUP ERRORS")
    print(pd.DataFrame(minutes_results["lineup_errors"]).to_string(index=False))

    # Save outputs
    if not args.season_batch:
        player_minutes.to_csv(
            OUTPUT_FILE.with_name("player_minutes.csv"),
            index=False
        )

    if not args.season_batch:
        minutes_results["team_validation"].to_csv(
            OUTPUT_FILE.with_name("team_minutes_validation.csv"),
            index=False
        )

    if not args.season_batch:
        player_box_score.to_csv(
            OUTPUT_FILE.with_name("player_box_score_with_minutes.csv"),
            index=False
        )

    # PLAYER MINUTES OUTPUTS
    if not args.season_batch:
        player_minutes.to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_player_minutes.csv"),
            index=False
        )

    if not args.season_batch:
        pd.DataFrame(minutes_results["lineup_history"]).to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_lineup_history.csv"),
            index=False
        )

    if not args.season_batch:
        pd.DataFrame(minutes_results["lineup_errors"]).to_csv(
            OUTPUT_FILE.with_name(f"{GAME_ID}_lineup_errors.csv"),
            index=False
        )

    # ==========================================
    # EXPORT ALL PLAY-BY-PLAY RECORDS
    # ==========================================
    def track_analytical_final(plays, regulation_periods, possession_changes, scoring_changes):
        """Track the trailing team's projected scoring after each timed play."""
        plays = plays.sort_values(["period_number", "row_number"], kind="stable").copy()
        periods = plays["period_number"]
        period_seconds = 2400 / regulation_periods
        seconds_left = (
            plays["clock_seconds_remaining"]
            + (regulation_periods - periods).clip(lower=0) * period_seconds
        )
        elapsed = (periods - 1).clip(upper=regulation_periods) * period_seconds
        elapsed += (periods - regulation_periods - 1).clip(lower=0) * 300
        elapsed += np.where(periods.le(regulation_periods), period_seconds, 300)
        elapsed -= plays["clock_seconds_remaining"]

        team_totals = []
        for side in ("left", "right"):
            team_rows = plays["team"].eq(plays[f"{side}_team"])
            points = scoring_changes.reindex(plays.index, fill_value=0).where(team_rows, 0).cumsum()
            possessions = possession_changes.reindex(plays.index, fill_value=0).where(team_rows, 0).cumsum()
            team_totals.append((points, possessions))

        (left_points, left_possessions), (right_points, right_possessions) = team_totals
        left_trails = left_points.lt(right_points)
        deficit = (left_points - right_points).abs()
        trailing_points = left_points.where(left_trails, right_points)
        trailing_possessions = left_possessions.where(left_trails, right_possessions)
        # Accumulate the full game, but start evaluating at 15 minutes elapsed.
        eligible = elapsed.ge(15 * 60)
        trailing_possessions = trailing_possessions.where(
            eligible & trailing_possessions.gt(0) & deficit.gt(0)
        )
        ppp = trailing_points / trailing_possessions
        possessions_left = trailing_possessions * seconds_left / elapsed.where(elapsed.gt(0))
        projected_points = 1.5 * ppp * possessions_left

        plays["analytical_seconds_left"] = seconds_left
        plays["analytical_score_margin"] = deficit
        plays["trailing_team"] = plays["left_team"].where(left_trails, plays["right_team"]).where(deficit.gt(0))
        plays["trailing_ppp"] = ppp
        plays["trailing_est_possessions_left"] = possessions_left
        plays["trailing_projected_points"] = projected_points
        status = deficit.ge(projected_points).astype("boolean")
        status = status.mask(projected_points.isna() & deficit.gt(0))
        close_game = deficit.lt(8)
        status = status.mask(elapsed.lt(15 * 60) | close_game, False)
        # Keep the last known pre-cutoff status through regulation and overtime.
        frozen = (seconds_left.le(60) | periods.gt(regulation_periods)).cummax()
        pre_cutoff_status = status.mask(frozen)
        plays["analytically_final"] = status.mask(
            frozen, pre_cutoff_status.ffill().fillna(False)
        ).mask(close_game, False)
        return plays


    # Use the same box-score possession estimate as the team efficiency table.
    possession_changes = pd.Series(0.0, index=df.index)
    possession_changes.loc[valid_shots.index] = 1
    possession_changes.loc[valid_free_throws.index] = 0.475
    possession_changes.loc[turnover_events.index] = 1
    possession_changes.loc[valid_team_rebounds.index[valid_team_rebounds["rebound_type"].eq("offensive")]] = -1
    scoring_changes = pd.concat([
        valid_shots.loc[valid_shots["shot_result"].eq("made"), "shot_value"],
        valid_free_throws.loc[valid_free_throws["ft_result"].eq("made"), "ft_result"].map({"made": 1}),
    ])
    df = track_analytical_final(df, base_periods, possession_changes, scoring_changes)
    evaluated = df.loc[df["analytically_final"].notna()]
    flagged = evaluated["analytically_final"]
    if flagged.any():
        first = evaluated.loc[flagged].iloc[0]
        print(f"\nFirst analytically final: {first['period']} {first['clock_raw']} ({first['score']})")
        if flagged.iloc[-1]:
            sustained = evaluated.loc[flagged.iloc[::-1].cummin()].iloc[0]
            print(f"Sustained analytically final: {sustained['period']} {sustained['clock_raw']} ({sustained['score']})")
    else:
        print("\nAnalytically final: no qualifying play")

    # Use the status entering each play so a threshold-crossing play counts
    # under the same status as the plays that preceded it.
    final_after_play = df["analytically_final"].ffill().fillna(False)
    final_before_play = final_after_play.shift(fill_value=False)
    transitions = df.loc[final_after_play.ne(final_before_play)]
    print("\nANALYTICALLY FINAL TRANSITIONS")
    if transitions.empty:
        print("No changes in status.")
    for play in transitions.itertuples():
        action = "Entered" if play.analytically_final else "Left"
        print(
            f"{action} analytically final: {play.period} {play.clock_raw} "
            f"({play.score}) — {play.event_text}"
        )

    competitive_efficiency = (
        df.assign(
            points=scoring_changes.reindex(df.index, fill_value=0),
            est_possessions=possession_changes.reindex(df.index, fill_value=0)
        )
        .loc[~final_before_play & df["team"].isin(team_efficiency["team"])]
        .groupby("team")[["points", "est_possessions"]]
        .sum()
        .reindex(team_efficiency["team"], fill_value=0)
        .reset_index()
    )
    competitive_possessions = competitive_efficiency["est_possessions"].where(
        competitive_efficiency["est_possessions"].gt(0)
    )
    competitive_efficiency["off_eff"] = 100 * competitive_efficiency["points"] / competitive_possessions
    competitive_efficiency["def_eff"] = np.nan
    if len(competitive_efficiency) == 2:
        competitive_efficiency["def_eff"] = competitive_efficiency["off_eff"].to_numpy()[::-1]

    print("\nCOMPETITIVE-PLAY EFFICIENCY (POINTS PER 100 ESTIMATED POSSESSIONS)")
    print(competitive_efficiency.to_string(
        index=False, na_rep="—", float_format="{:.1f}".format,
        formatters={"est_possessions": "{:.3f}".format}
    ))

    df["garbage_time_before_play"] = final_before_play
    if not args.season_batch:
        df.to_csv(OUTPUT_FILE, index=False, encoding="utf-8-sig")


    print(f"Game ID: {GAME_ID}")
    print(f"Total records: {len(df)}")
    print(f"Periods found: {df['period'].nunique() if not df.empty else 0}")
    #print(f"Player events: {(df['row_type'] == 'player_event').sum()}")
    #print(f"Game markers: {(df['row_type'] == 'game_marker').sum()}")
    #print(f"Output: {OUTPUT_FILE}")








    if args.reference_minutes:
        comparison = compare_player_minutes(player_minutes, args.reference_minutes, args.minutes_tolerance)
        comparison_file = OUTPUT_FILE.with_name(f"{GAME_ID}_minutes_comparison.csv")
        comparison.to_csv(comparison_file, index=False)
        matched_errors = comparison["absolute_error_seconds"].dropna()
        print("\nPLAYER MINUTES COMPARISON")
        print(comparison["status"].value_counts().to_string())
        print(f"Matched players: {len(matched_errors)} of {len(comparison)} player rows")
        if not matched_errors.empty:
            print(f"Mean absolute error: {matched_errors.mean():.2f} seconds")
            print(f"Maximum absolute error: {matched_errors.max():.2f} seconds")
        print(f"Comparison CSV: {comparison_file}")


    if args.export_lineup_possessions:
        lineup_possessions = build_lineup_possessions(
            df, minutes_results["lineup_history"], valid_shots, valid_free_throws,
            rebound_events, GAME_ID, args.crest_d1_names,
        )
        if not args.season_batch:
            path = OUTPUT_FILE.with_name("lineup_possessions.parquet")
            write_lineup_possessions(lineup_possessions, path)
            print(f"CREST input: {len(lineup_possessions):,} possessions at {path}")

    # Write the game summary last so a batch can resume completed games.
    team_game = team_efficiency[["team", "points", "est_possessions"]].rename(
        columns={"points": "full_points", "est_possessions": "full_possessions"}
    ).merge(
        competitive_efficiency[["team", "points", "est_possessions"]].rename(
            columns={"points": "competitive_points", "est_possessions": "competitive_possessions"}
        ),
        on="team", validate="one_to_one"
    ).assign(regulation_periods=base_periods)
    if args.season_batch:
        player_box_score = add_player_on_court_stats(
            player_box_score, player_minutes, minutes_results["lineup_history"],
            df, possession_changes, scoring_changes
        )
        first_final = evaluated.loc[flagged].iloc[0] if flagged.any() else None
        sustained_final = (
            evaluated.loc[flagged.iloc[::-1].cummin()].iloc[0]
            if not flagged.empty and flagged.iloc[-1] else None
        )
        for label, play in (("first", first_final), ("sustained", sustained_final)):
            for field in ("period", "clock_raw", "score"):
                team_game[f"{label}_analytically_final_{field}"] = (
                    play[field] if play is not None else None
                )
        tables = {
            "player_box_scores": player_box_score,
            "team_box_scores": team_box_score,
            "team_game_stats": team_game,
        }
        if args.export_lineup_possessions:
            tables["lineup_possessions"] = lineup_possessions
        return tables

    summary_file = OUTPUT_FILE.with_name(f"{GAME_ID}_team_game.csv")
    temporary_summary = summary_file.with_suffix(".csv.tmp")
    team_game.to_csv(temporary_summary, index=False)
    temporary_summary.replace(summary_file)


def build_lineup_possessions(df, history, shots, free_throws, rebounds, game_id, d1_names):
    """Reconstruct competitive possessions from the NCAA feed's gameplay events."""
    plays = df.sort_values(["period_number", "clock_seconds_remaining", "row_number"],
                           ascending=[True, False, True])
    teams = tuple(plays.iloc[0][["left_team", "right_team"]])
    if len(set(teams)) != 2 or not all(isinstance(team, str) and team for team in teams):
        raise ValueError("Possession export requires two identified teams.")
    other = dict(zip(teams, reversed(teams)))
    timeline = {}
    history_columns = ["team", "period", "clock", "event_row", "active_players"]
    for key, group in pd.DataFrame(history, columns=history_columns).groupby(["team", "period"]):
        timeline[key] = sorted(((-row.clock, row.event_row), tuple(row.active_players))
                               for row in group.itertuples())

    def lineup(team, play):
        changes = timeline.get((team, play.period_number), [])
        index = bisect_left(changes, (-play.clock_seconds_remaining, play.row_number), key=lambda item: item[0])
        return changes[index - 1][1] if index else ()

    for events, columns in [
        (shots, ["shot_value", "shot_result"]),
        (free_throws, ["ft_attempt_number", "ft_total_attempts", "ft_result"]),
        (rebounds, ["rebound_type", "rebound_deadball"]),
    ]:
        keys = ["period_number", "row_number"]
        plays = plays.merge(events[keys + columns], on=keys, how="left", validate="one_to_one", sort=False)

    plays["rebound_deadball"] = plays["rebound_deadball"].where(plays["rebound_deadball"].notna(), True)
    plays["rebound_type"] = plays["rebound_type"].fillna("")
    plays["ft_total_attempts"] = pd.to_numeric(plays["ft_total_attempts"], errors="coerce").astype(float)
    plays["ft_attempt_number"] = pd.to_numeric(plays["ft_attempt_number"], errors="coerce").fillna(1)
    unnumbered = plays["ft_total_attempts"].isna() & plays["ft_result"].notna()
    plays.loc[unnumbered, "ft_total_attempts"] = 1
    possessions = []
    active = None

    def touch(team, row):
        nonlocal active
        if active and active["team"] != team:
            close("change of control")
        if active is None:
            active = dict(team=team, points=0, first=row, last=row)
        active["last"] = row

    def close(reason):
        nonlocal active
        if active is None:
            return
        offensive = active["team"]
        first, last = active["first"], active["last"]
        clubs = (offensive, other[offensive])
        units = tuple(lineup(team, first) for team in clubs)
        stable = all(
            len(unit) == 5 and unit == lineup(team, last) and not any(
                (-first.clock_seconds_remaining, first.row_number) <= stamp
                < (-last.clock_seconds_remaining, last.row_number) and changed != unit
                for stamp, changed in timeline[team, first.period_number]
            )
            for team, unit in zip(clubs, units)
        )
        possessions.append(dict(team=offensive, points=active["points"], reason=reason,
                                competitive=not first.garbage_time_before_play, stable=stable,
                                off=units[0], defense=units[1]))
        active = None

    # Decode the NCAA feed at each game clock. It can list a free-throw trip
    # backwards, and can list a putback before the same-clock offensive rebound.
    for _, period in plays.groupby("period_number", sort=False):
        for _, group in period.groupby("clock_seconds_remaining", sort=False):
            rows = list(group.itertuples(index=False))
            and_one = {(r.team, r.player) for r in rows if r.ft_total_attempts == 1}
            trips = defaultdict(list)
            for row in rows:
                if pd.notna(row.ft_total_attempts):
                    trips[row.team, row.player, row.ft_total_attempts].append(row)
            consumed = set()
            # A rebound after an earlier-clock miss can be listed after the new
            # team's same-clock free throws. Resolve that change of control first.
            if active and active["last"].clock_seconds_remaining > rows[0].clock_seconds_remaining:
                for row in rows:
                    if not row.rebound_deadball and row.rebound_type == "defensive" and (
                        isinstance(row.team, str) and row.team in teams and row.team != active["team"]
                    ):
                        active["last"] = row
                        close("defensive rebound")
                        consumed.add(row.row_number)
                        break
            for row in rows:
                if row.row_number in consumed or not isinstance(row.team, str) or row.team not in teams:
                    continue
                team = row.team
                if pd.notna(row.shot_result):
                    touch(team, row)
                    if row.shot_result == "made":
                        active["points"] += int(row.shot_value)
                        if (team, row.player) not in and_one:
                            close("made field goal")
                elif pd.notna(row.ft_total_attempts):
                    touch(team, row)
                    active["points"] += row.ft_result == "made"
                    attempt_rows = trips[team, row.player, row.ft_total_attempts]
                    if row.row_number == attempt_rows[-1].row_number:
                        final = max(attempt_rows, key=lambda item: item.ft_attempt_number)
                        if final.ft_result == "made":
                            close("made final free throw")
                elif row.event_type == "turnover":
                    touch(team, row)
                    close("turnover")
                elif not row.rebound_deadball:
                    if row.rebound_type == "defensive" and active and active["team"] != team:
                        active["last"] = row
                        close("defensive rebound")
                    elif row.rebound_type == "offensive" and active and active["team"] == team:
                        touch(team, row)
                elif row.event_type == "jump_ball" and row.event_text.endswith((" won", " heldball")):
                    if active and active["team"] != team:
                        active["last"] = row
                        close("held ball")
        close("period end")

    d1_vs_d1 = all(crest_team_key(team) in d1_names for team in teams)
    recovered_points = Counter()
    rows = []
    for number, possession in enumerate(possessions, start=1):
        club = possession["team"]
        recovered_points[club] += possession["points"]
        row = {
            "game_id": str(game_id),
            "possession_id": number,
            "offense_team": club,
            "defense_team": other[club],
            "points": possession["points"],
            "competitive": possession["competitive"],
            "d1_vs_d1": d1_vs_d1,
            "stable_lineup": possession["stable"] and possession["reason"] != "change of control",
        }
        for prefix, team, lineup_players in (
            ("off", club, possession["off"]),
            ("def", other[club], possession["defense"]),
        ):
            for index in range(5):
                row[f"{prefix}_player_{index + 1}"] = (
                    json.dumps([crest_team_key(team), lineup_players[index]], ensure_ascii=False)
                    if index < len(lineup_players) else None
                )
        rows.append(row)

    score_pairs = plays["score"].str.extract(r"^(\d+)\s*-\s*(\d+)$").dropna().astype(int)
    if not rows or score_pairs.empty or any(
        recovered_points[team] != score_pairs[column].max() for column, team in enumerate(teams)
    ):
        print(f"CREST {game_id}: reconstructed scoring did not reconcile. Excluding its possessions.")
        for row in rows:
            row["stable_lineup"] = False
    return pd.DataFrame(rows)


def write_lineup_possessions(frame, path):
    temporary = path.with_suffix(".tmp")
    frame.to_parquet(temporary, index=False)
    temporary.replace(path)


def add_player_on_court_stats(box, minutes, history, plays, possessions, scoring):
    """Credit scoring and possession estimates to the reconstructed lineup entering each play."""
    keys = ["team", "player"]
    minutes_only = minutes.loc[minutes["seconds_played"].gt(0)].merge(
        box[keys], on=keys, how="left", indicator=True
    ).query("_merge == 'left_only'").drop(columns="_merge")
    for col in box.columns.difference(minutes_only.columns):
        if col not in {"fg_percentage", "fg2_percentage", "fg3_percentage",
                       "ft_percentage", "two_point_paint_rate", "ast_to"}:
            minutes_only[col] = 0
    box = pd.concat([box, minutes_only.reindex(columns=box.columns)], ignore_index=True)

    changes = defaultdict(list)
    for state in history:
        changes[state["team"], state["period"]].append(
            ((-state["clock"], state["event_row"]), state["active_players"])
        )
    timeline = {}
    for key, states in changes.items():
        states.sort(key=lambda state: state[0])
        timeline[key] = ([state[0] for state in states], [state[1] for state in states])

    columns = ["off_possessions", "def_possessions", "plus_minus"]
    totals = defaultdict(lambda: [0.0, 0.0, 0])
    teams = tuple(box["team"].unique())
    incomplete = set()
    plays = plays.assign(possessions=possessions, points=scoring.reindex(plays.index, fill_value=0))
    for play in plays.loc[plays["possessions"].ne(0) | plays["points"].ne(0)].itertuples():
        if play.team not in teams or pd.isna(play.period_number) or pd.isna(play.clock_seconds_remaining):
            incomplete.update(teams)
            continue
        for team in teams:
            stamps, lineups = timeline.get((team, play.period_number), ([], []))
            index = bisect_left(stamps, (-play.clock_seconds_remaining, play.row_number)) - 1
            if index < 0 or len(lineups[index]) != 5:
                incomplete.add(team)
                continue
            offense = team == play.team
            for player in lineups[index]:
                record = totals[team, player]
                record[0 if offense else 1] += play.possessions
                record[2] += int(play.points) * (1 if offense else -1)

    for index, column in enumerate(columns):
        box[column] = [
            totals[team, player][index] if team not in incomplete and (team, player) in totals
            else (0 if team not in incomplete and pd.notna(seconds) and seconds > 0 else None)
            for team, player, seconds in box[[*keys, "seconds_played"]].itertuples(index=False, name=None)
        ]
    return box


def run_sportsdataverse_season(args):
    """Process a season snapshot and reuse results for contests whose plays have not changed."""
    import polars as pl

    snapshot = pl.scan_parquet(args.input)
    columns = sportsdataverse_columns(snapshot.collect_schema().names())
    season_plays = snapshot.select(*columns, "game_date").collect()
    seasons = season_plays["season"].unique().to_list()
    if len(seasons) != 1 or seasons[0] is None:
        raise ValueError("Expected a nonempty Parquet file with exactly one season.")
    season = int(seasons[0])
    output_root = BASE_DIR / "ranking_experiments" if args.comparison_rankings else args.output_dir
    root = output_root / args.league / str(season)
    checkpoints = root / "checkpoints"
    checkpoints.mkdir(parents=True, exist_ok=True)
    script_digest = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    table_names = ("player_box_scores", "team_box_scores", "team_game_stats")
    crest_roster = sorted(args.crest_d1_names) if args.export_lineup_possessions else None
    if args.export_lineup_possessions:
        table_names += ("lineup_possessions",)
    compiled = {name: [] for name in table_names}
    results = []
    contests = season_plays.partition_by("contest_id")
    print(f"Processing {len(contests):,} {args.league.upper()} contests for {season}", flush=True)

    for index, contest in enumerate(contests, 1):
        contest_id = str(contest["contest_id"][0])
        status = "failed"
        error = ""
        try:
            if not contest_id.isascii() or not contest_id.isdecimal():
                raise ValueError("Missing or invalid NCAA contest ID")
            plays = contest.to_dicts()
            digest = hashlib.sha256(
                json.dumps([script_digest, args.league, crest_roster, plays], ensure_ascii=False, default=str).encode("utf-8")
            ).hexdigest()
            checkpoint = checkpoints / f"{contest_id}.json"
            cached = json.loads(checkpoint.read_text(encoding="utf-8")) if checkpoint.is_file() else {}
            if cached.get("digest") == digest:
                tables = cached["tables"]
                status = "cached"
            else:
                records = normalize_sportsdataverse_plays(plays, int(contest_id), args.league)
                with redirect_stdout(io.StringIO()):
                    frames = process_game(args, int(contest_id), records=records)
                tables = {}
                for name, frame in frames.items():
                    frame = frame.assign(contest_id=contest_id, season=season, league=args.league,
                                         game_date=plays[0]["game_date"])
                    tables[name] = json.loads(frame.to_json(orient="records", double_precision=15))
                temporary = checkpoint.with_suffix(".tmp")
                temporary.write_text(
                    json.dumps({"digest": digest, "tables": tables}, ensure_ascii=False),
                    encoding="utf-8",
                )
                temporary.replace(checkpoint)
                status = "compiled"
            for name in table_names:
                compiled[name].extend(tables[name])
        except (Exception, SystemExit) as exc:
            error = str(exc)
            status = "failed"
            print(f"Contest {contest_id} failed: {error}", flush=True)
        results.append({"contest_id": contest_id, "plays": contest.height,
                        "status": status, "error": error})
        if index % 100 == 0 or index == len(contests):
            print(f"{index:,}/{len(contests):,} contests checked", flush=True)

    for name, rows in {**compiled, "contest_status": results}.items():
        path = root / f"{name}.csv"
        temporary = path.with_suffix(".tmp")
        frame = pd.DataFrame(rows)
        if name != "contest_status":
            keys = ["league", "season", "contest_id", "game_date"]
            frame = frame.reindex(columns=keys + [col for col in frame.columns if col not in keys])
        if name == "lineup_possessions":
            write_lineup_possessions(frame, root / "lineup_possessions.parquet")
            continue
        frame.to_csv(temporary, index=False, encoding="utf-8-sig")
        temporary.replace(path)

    failed = sum(result["status"] == "failed" for result in results)
    print(f"{len(results) - failed:,} contests included, {failed:,} failed. Results: {root}")
    if args.comparison_rankings:
        write_comparison_rankings(root, args.d1_teams)
        if failed:
            print(f"Comparison excludes {failed:,} failed contests. See {root / 'contest_status.csv'}.")

    return int(bool(failed))


def write_comparison_rankings(root, roster_path):
    from compile_season_stats import compile_teams, load_d1_roster

    roster, aliases = load_d1_roster(roster_path)
    teams, _ = compile_teams(root, roster, aliases)
    rated = teams.dropna(subset=["competitive_adj_net_eff"]).sort_values(
        ["competitive_adj_net_eff", "team"], ascending=[False, True]
    )
    if rated.empty:
        raise ValueError("No teams have a competitive adjusted net efficiency.")
    ranked = rated.copy()
    ranked.insert(0, "rank", range(1, len(ranked) + 1))
    columns = [
        "rank", "team", "conference", "league", "season", "record", "games",
        "competitive_adj_net_eff", "competitive_adj_oe", "competitive_adj_de",
    ]
    output = root / "candidate_team_rankings.csv"
    temporary = output.with_suffix(".tmp")
    ranked[[column for column in columns if column in ranked]].to_csv(
        temporary, index=False, encoding="utf-8-sig", float_format="%.6f"
    )
    temporary.replace(output)
    print(f"Comparison rankings: {len(ranked):,} teams written to {output}")


if args.season_batch:
    if not sportsdataverse_input or args.input.suffix.lower() != ".parquet":
        parser.error("--season-batch requires --input with a SportsDataverse season Parquet file")
    if args.game_id or args.reference_minutes:
        parser.error("--season-batch cannot be combined with --game-id or --reference-minutes")
    try:
        raise SystemExit(run_sportsdataverse_season(args))
    except (OSError, ImportError, ValueError) as exc:
        parser.exit(1, f"Could not compile season: {exc}\n")

process_game(args, args.game_id or input_game_id or DEFAULT_GAME_ID)



