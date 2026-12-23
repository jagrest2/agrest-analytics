"""Append new NCAA contests and refresh Agrest Analytics season ratings."""

import argparse
import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent
REPO = "sportsdataverse/sportsdataverse-data"
REQUIRED_COLUMNS = {
    "contest_id", "season", "period", "clock", "away", "home",
    "away_score", "home_score", "event_team", "event_description",
    "game_date",
}


def request(url, timeout=60):
    return urlopen(Request(url, headers={"User-Agent": "AgrestAnalytics-SDV-Refresh"}), timeout=timeout)


def release_asset(league, season):
    tag = f"ncaa_{league}_pbp"
    api = f"https://api.github.com/repos/{REPO}/releases"
    with request(f"{api}/tags/{tag}") as response:
        release = json.load(response)
    name = f"{tag}_{season}.parquet"
    page = 1
    while True:
        with request(f"{api}/{release['id']}/assets?per_page=100&page={page}") as response:
            assets = json.load(response)
        for asset in assets:
            if asset["name"] == name and asset["state"] == "uploaded":
                return asset
        if len(assets) < 100:
            raise ValueError(f"SportsDataverse has not published {name}.")
        page += 1


def download_asset(asset, path):
    digest = hashlib.sha256()
    size = 0
    with request(asset["browser_download_url"], timeout=120) as response, path.open("wb") as output:
        while chunk := response.read(1024 * 1024):
            output.write(chunk)
            digest.update(chunk)
            size += len(chunk)
    if size != asset["size"]:
        raise ValueError("Download size differs from GitHub's release metadata.")
    expected = asset.get("digest")
    if expected and expected.startswith("sha256:") and expected[7:] != digest.hexdigest():
        raise ValueError("Download checksum differs from GitHub's release metadata.")


def append_new_contests(cache, snapshot, season, staging):
    import polars as pl

    incoming = pl.scan_parquet(snapshot)
    missing = REQUIRED_COLUMNS - set(incoming.collect_schema().names())
    if missing:
        raise ValueError(f"Snapshot is missing columns: {', '.join(sorted(missing))}")
    contest_key = pl.col("contest_id").cast(pl.String)
    profile = incoming.select(
        pl.len().alias("rows"),
        (pl.col("season").cast(pl.Int64) != season).fill_null(True).any().alias("wrong_season"),
        (~contest_key.str.contains(r"^[0-9]+$")).fill_null(True).any().alias("invalid_id"),
    ).collect().row(0, named=True)
    if not profile["rows"] or profile["wrong_season"] or profile["invalid_id"]:
        raise ValueError("Snapshot must contain valid contest IDs from the requested season.")

    if cache.exists():
        current = pl.scan_parquet(cache)
        known = current.select(contest_key.alias("_contest_key")).unique()
        extra = (
            incoming.with_columns(contest_key.alias("_contest_key"))
            .join(known, on="_contest_key", how="anti", maintain_order="left")
            .drop("_contest_key")
            .collect()
        )
        if extra.is_empty():
            return 0
        # Keep the original field types so existing per-game parser checkpoints remain reusable.
        schema = current.collect_schema()
        missing = REQUIRED_COLUMNS - set(schema.names())
        if missing:
            raise ValueError(f"Existing season file is missing columns: {', '.join(sorted(missing))}")
        columns = [
            pl.col(name).cast(dtype) if name in extra.columns else pl.lit(None, dtype=dtype).alias(name)
            for name, dtype in schema.items()
        ]
        combined = pl.concat([current, extra.select(columns).lazy()])
        count = extra["contest_id"].n_unique()
    else:
        combined = incoming
        count = incoming.select(contest_key.n_unique()).collect().item()

    combined.sink_parquet(staging)
    staging.replace(cache)
    return count


def report(message, log):
    print(message, file=log, flush=True)
    print(message, flush=True)


def stream_command(arguments, log):
    command = [sys.executable, "-X", "utf8", "-u", *arguments]
    with subprocess.Popen(
        command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf-8", errors="replace",
    ) as process:
        try:
            for line in process.stdout:
                report(line.rstrip("\n"), log)
            return process.wait()
        except KeyboardInterrupt:
            if process.poll() is None:
                process.terminate()
                process.wait()
            raise


def run_pipeline(cache, league, season, roster, log):
    # The parser returns 1 when individual contests fail. Its status CSV is
    # written last, so only compile if this run produced a fresh one.
    results = ROOT / "sportsdataverse_pbp" / league / str(season)
    status = results / "contest_status.csv"
    previous = status.stat().st_mtime_ns if status.exists() else None
    report("Checking contest checkpoints and parsing games as needed...", log)
    arguments = [str(ROOT / "parse_ncaa_pbp.py"), "--season-batch",
                 "--league", league, "--input", str(cache)]
    if league == "mbb":
        arguments += ["--d1-teams", str(roster), "--export-lineup-possessions"]
    exit_code = stream_command(arguments, log)
    if not status.exists() or status.stat().st_mtime_ns == previous or exit_code not in (0, 1):
        raise RuntimeError(f"Parser failed before producing new contest status (exit {exit_code}).")
    if exit_code:
        report(f"Some contests failed to parse. See {status}.", log)
    report("Compiling season stats and ratings...", log)
    arguments = [str(ROOT / "compile_season_stats.py"), str(results), "--d1-teams", str(roster)]
    exit_code = stream_command(arguments, log)
    if exit_code:
        raise subprocess.CalledProcessError(exit_code, arguments)


def refresh(args, connection, log):
    league, season = args.league, args.season
    home = ROOT / "pbp" / "cbb_play_by_play"
    home.mkdir(parents=True, exist_ok=True)
    cache = home / f"ncaa_{league}_pbp_{season}.parquet"
    state = dict(connection.execute("SELECT key, value FROM refresh_state"))
    with tempfile.TemporaryDirectory(prefix="sdv-refresh-", dir=home) as temporary:
        work = Path(temporary)
        if not args.snapshot:
            report("Checking the SportsDataverse release...", log)
        asset = None if args.snapshot else release_asset(league, season)
        signature = (
            json.dumps([asset[k] for k in ("id", "updated_at", "size")] + [asset.get("digest")])
            if asset else None
        )
        if args.snapshot or not cache.exists() or signature != state.get("asset"):
            snapshot = args.snapshot or work / "download.parquet"
            if asset:
                report(f"Downloading {asset['name']}...", log)
                download_asset(asset, snapshot)
            count = append_new_contests(cache, snapshot, season, work / "merged.parquet")
            report(f"Added {count:,} new contests to {cache.name}.", log)
        else:
            report("SportsDataverse release is unchanged.", log)

    cache_stat = cache.stat()
    signature_input = hashlib.sha256()
    signature_input.update(f"{cache_stat.st_size}:{cache_stat.st_mtime_ns}".encode())
    for path in (ROOT / "parse_ncaa_pbp.py", ROOT / "compile_season_stats.py", args.d1_teams):
        signature_input.update(hashlib.sha256(path.read_bytes()).digest())
    build = signature_input.hexdigest()
    results = ROOT / "sportsdataverse_pbp" / league / str(season)
    output_names = ["team_season_stats.csv", "player_season_stats.csv", "contest_status.csv"]
    if league == "mbb":
        output_names.append("lineup_possessions.parquet")
    outputs_exist = all((results / name).is_file() for name in output_names)
    rebuild_games = args.rebuild or build != state.get("build") or not outputs_exist
    if rebuild_games:
        run_pipeline(cache, league, season, args.d1_teams, log)
    else:
        report("Season ratings are up to date.", log)
    connection.execute("INSERT OR REPLACE INTO refresh_state VALUES ('build', ?)", (build,))
    if signature:
        connection.execute("INSERT OR REPLACE INTO refresh_state VALUES ('asset', ?)", (signature,))
    if league == "mbb":
        fitter = ROOT / "fit_crest.py"
        clip_build = hashlib.sha256(build.encode() + fitter.read_bytes()).hexdigest()
        rankings = results / "rankings_sos"
        clip_outputs = ("crest_player_ratings.csv", "crest_player_games.csv")
        rebuild_clip = (rebuild_games or clip_build != state.get("clip_build")
                        or not all((rankings / name).is_file() for name in clip_outputs))
        if rebuild_clip:
            report("Updating schedule-adjusted CLIP rankings...", log)
            arguments = [
                str(fitter), "--input", str(results / "lineup_possessions.parquet"),
                "--team-ratings", str(results / "team_season_stats.csv"),
                "--output-dir", str(rankings), "--rank-by", "volume",
                "--min-possessions", "300",
            ]
            exit_code = stream_command(arguments, log)
            if exit_code:
                raise subprocess.CalledProcessError(exit_code, arguments)
            connection.execute("INSERT OR REPLACE INTO refresh_state VALUES ('clip_build', ?)", (clip_build,))
        else:
            report("CLIP rankings are up to date.", log)

        if args.player_stats_output:
            exporter = ROOT / "export_player_stats.py"
            export_build = hashlib.sha256(clip_build.encode() + exporter.read_bytes()).hexdigest()
            if (rebuild_clip or export_build != state.get("player_stats_build")
                or state.get("player_stats_output") != str(args.player_stats_output)
                or not args.player_stats_output.is_file()):
                report("Updating Player Stats leaderboard...", log)
                arguments = [
                    str(exporter), str(results), "--d1-teams", str(args.d1_teams),
                    "--output", str(args.player_stats_output),
                ]
                exit_code = stream_command(arguments, log)
                if exit_code:
                    raise subprocess.CalledProcessError(exit_code, arguments)
                connection.executemany("INSERT OR REPLACE INTO refresh_state VALUES (?, ?)", [
                    ("player_stats_build", export_build),
                    ("player_stats_output", str(args.player_stats_output)),
                ])
            else:
                report("Player Stats leaderboard is up to date.", log)

        arguments = [str(ROOT / "cutline_routes.py"), "--season", str(season), "--build-core-rankings"]
        exit_code = stream_command(arguments, log)
        if exit_code:
            raise subprocess.CalledProcessError(exit_code, arguments)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--league", choices=("mbb", "wbb"), required=True)
    parser.add_argument("--season", type=int, default=2027, help="Season ending year (default: 2027)")
    parser.add_argument("--d1-teams", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, help="Use a local Parquet snapshot instead of GitHub")
    parser.add_argument("--rebuild", action="store_true", help="Run the parser and compiler even without new games")
    parser.add_argument("--player-stats-output", type=Path,
                        help="Leaderboard CSV path (defaults to project-root player_stats.csv for MBB 2027)")
    args = parser.parse_args()
    if args.player_stats_output:
        if args.league != "mbb":
            parser.error("--player-stats-output is supported for MBB.")
        args.player_stats_output = args.player_stats_output.resolve()
    elif args.league == "mbb" and args.season == 2027:
        args.player_stats_output = ROOT / "player_stats.csv"
    args.d1_teams = args.d1_teams.resolve()
    if args.snapshot:
        args.snapshot = args.snapshot.resolve()
    required_files = [args.d1_teams, ROOT / "parse_ncaa_pbp.py", ROOT / "compile_season_stats.py"]
    if args.league == "mbb":
        required_files.append(ROOT / "fit_crest.py")
    if args.player_stats_output:
        required_files.append(ROOT / "export_player_stats.py")
    for path in required_files:
        if not path.is_file():
            parser.error(f"Required file is missing: {path}")

    state_dir = ROOT / "sportsdataverse_pbp" / args.league / str(args.season)
    state_dir.mkdir(parents=True, exist_ok=True)
    log_path = state_dir / "refresh.log"
    try:
        connection = sqlite3.connect(state_dir / "refresh.sqlite", timeout=0)
        try:
            connection.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            connection.close()
            if "locked" in str(exc):
                print(f"A refresh is already running for {args.league} {args.season}.")
                return 0
            raise
        try:
            with connection, log_path.open("a", encoding="utf-8") as log:
                connection.execute("CREATE TABLE IF NOT EXISTS refresh_state (key TEXT PRIMARY KEY, value TEXT)")
                report(f"\n[{datetime.now().astimezone().isoformat(timespec='seconds')}] Refresh started", log)
                try:
                    refresh(args, connection, log)
                except Exception as exc:
                    report(f"Refresh failed: {exc}", log)
                    raise
                report("Refresh finished.", log)
        finally:
            connection.close()
    except Exception as exc:
        print(f"Refresh failed: {exc}. See {log_path}", file=sys.stderr)
        return 1
    print(f"Refresh finished. See {log_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
