"""Import SportsDataverse ESPN rosters and match them to Agrest player exports."""

import argparse
import csv
import re
import unicodedata
from collections import Counter, defaultdict
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from print_player_roles import height_inches
from team_schedule import aliases_for, team_key


# Match roster variants while keeping the Agrest label in the export.
SCHOOL_NAME_GROUPS = (
    ("Southeastern La.", "Southeastern Louisiana", "SE Louisiana", "SELA"),
    ("LSU New Orleans", "New Orleans", "UNO"),
    ("Southern U.", "Southern", "Southern University", "Southern (LA)"),
    ("Saint Mary's (CA)", "Saint Mary's", "St. Mary's (CA)", "Saint Mary's College", "Saint Mary's College of California"),
    ("SIUE", "SIU Edwardsville", "Southern Illinois Edwardsville", "Southern Illinois University Edwardsville"),
    ("Col. of Charleston", "Charleston", "College of Charleston", "Charleston (SC)"),
    ("ULM", "UL Monroe", "Louisiana-Monroe", "Louisiana Monroe", "University of Louisiana at Monroe"),
    ("UNI", "Northern Iowa", "University of Northern Iowa"),
    ("Central Conn. St.", "Central Connecticut", "Central Connecticut State", "Cent. Conn. St.", "CCSU"),
    ("IU Indy", "IU Indianapolis", "IUPUI", "Indiana University Indianapolis", "IU-Indianapolis"),
    ("Lamar University", "Lamar"),
    ("UNCW", "UNC Wilmington", "North Carolina Wilmington"),
    ("Prairie View", "Prairie View A&M", "Prairie View A&M University"),
    ("SFA", "Stephen F. Austin", "Stephen F Austin"),
    ("LMU (CA)", "Loyola Marymount", "Loyola Marymount University"),
    ("Charleston So.", "Charleston Southern"),
    ("A&M-Corpus Christi", "Texas A&M-Corpus Christi", "Texas A&M Corpus Christi", "Texas A&M-CC",
     "Texas A&M CC", "TAMUCC"),
)
ROSTER_SCHOOL_ALIASES = {
    team_key(name): team_key(group[0]) for group in SCHOOL_NAME_GROUPS for name in group
}


def name_key(value):
    text = unicodedata.normalize("NFKD", value.casefold())
    return re.sub(r"[^a-z0-9]+", "", text)


def read_sdv_parquet(tag, filename, source=None):
    import polars as pl

    if source is None:
        url = f"https://github.com/sportsdataverse/sportsdataverse-data/releases/download/{tag}/{filename}"
        request = Request(url, headers={"User-Agent": "AgrestAnalytics-Roster"})
        try:
            with urlopen(request, timeout=90) as response:
                source = BytesIO(response.read())
        except HTTPError as exc:
            raise ValueError(f"{filename} download failed with HTTP {exc.code}.") from exc
    try:
        return pl.read_parquet(source)
    except pl.exceptions.PolarsError as exc:
        raise ValueError(f"Could not read {filename}: {exc}") from exc


def school_key(name, aliases):
    key = team_key(name)
    canonical = team_key(aliases.get(key, name))
    return ROSTER_SCHOOL_ALIASES.get(key, ROSTER_SCHOOL_ALIASES.get(canonical, canonical))


def resolve_roster_schools(rows, season_players, aliases):
    labels = {}
    known_keys = {school_key(player["team"], aliases) for player in season_players if player["team"].strip()}
    for key in known_keys:
        labels.setdefault(name_key(key), set()).add(key)

    resolved = []
    for row in rows:
        available = [str(row.get(field) or "").strip() for field in
                     ("team_short_display_name", "team_display_name", "team_slug")]
        school = None
        for label in available:
            if not label:
                continue
            key = school_key(label.replace("-", " "), aliases)
            possibilities = labels.get(name_key(key), set())
            if key in known_keys or len(possibilities) == 1:
                school = key if key in known_keys else next(iter(possibilities))
                break

        if school is None:
            # A full ESPN display name can append a mascot. Match the longest school
            # prefix at a word boundary, e.g. San Diego State before San Diego.
            for label in available[1:]:
                words = label.replace("-", " ").split()
                for end in range(len(words) - 1, 0, -1):
                    possibilities = labels.get(name_key(school_key(" ".join(words[:end]), aliases)), set())
                    if len(possibilities) == 1:
                        school = next(iter(possibilities))
                        break
                if school:
                    break
        resolved.append({**row, "team_short_display_name": school or available[0] or available[1] or available[2]})
    return resolved


def read_rosters(season, source=None, *, player_core=False, season_players=(), aliases=None):
    import polars as pl

    frame = read_sdv_parquet("espn_mens_college_basketball_rosters", f"rosters_{season}.parquet", source)
    required = {"season", "height"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"SportsDataverse roster is missing: {', '.join(sorted(missing))}")
    frame = frame.filter(pl.col("season").cast(pl.Int32, strict=False) == season)
    rows = resolve_roster_schools(frame.to_dicts(), season_players, aliases or {})
    roster_columns = {*frame.columns, "team_short_display_name"}
    rosters = decode_rosters(rows, roster_columns, season)
    if not player_core:
        return rosters, []

    bio = read_sdv_parquet("espn_mens_college_basketball_player_core", f"player_core_{season}.parquet")
    if not {"current_team_id", "athlete_id", "height"}.issubset(bio.columns):
        raise ValueError("SportsDataverse player_core is missing team, athlete, or height fields.")
    if "season" in bio.columns:
        bio = bio.filter(pl.col("season").cast(pl.Int32, strict=False) == season)
    return rosters, decode_player_core(rows, bio.iter_rows(named=True))


def player_name_variants(row):
    first = str(row.get("first_name") or "").strip()
    last = str(row.get("last_name") or "").strip()
    return {
        str(value).strip()
        for value in (row.get("full_name"), row.get("display_name"), f"{first} {last}" if first and last else "")
        if value and str(value).strip()
    }


def decode_player_core(roster_rows, bio_rows):
    school_labels = defaultdict(set)
    for row in roster_rows:
        school = row.get("team_short_display_name") or row.get("team_display_name")
        if school and row.get("team_id") is not None:
            school_labels[str(row["team_id"])].add(school.strip())

    teams = defaultdict(list)
    for row in bio_rows:
        schools = school_labels.get(str(row.get("current_team_id")), set())
        name = (row.get("full_name") or row.get("display_name") or "").strip()
        height = height_inches(row.get("height")) or height_inches(row.get("display_height"))
        if len(schools) == 1 and name and height is not None:
            teams[next(iter(schools))].append({
                "name": name, "name_variants": player_name_variants(row), "height": height, "position": "",
            })
    return [{"team": team, "players": players} for team, players in teams.items()]


def fill_missing_heights(rows, bio_rows):
    updated = 0
    for primary, secondary in zip(rows, bio_rows, strict=True):
        if (primary["team"], primary["player"]) != (secondary["team"], secondary["player"]):
            raise ValueError("Player core results do not match the roster export order.")
        if primary["height"] is None and secondary["height"] is not None:
            primary["height"] = secondary["height"]
            primary["coverage"] = "complete" if primary["position"] else "source missing position"
            updated += 1
    return updated


def decode_rosters(rows, columns, season):
    groups = (
        ("team_short_display_name", "team_display_name"),
        ("full_name", "display_name"),
        ("position_name", "position_abbreviation"),
    )
    for names in groups:
        if not any(name in columns for name in names):
            raise ValueError(f"SportsDataverse roster needs one of: {', '.join(names)}")

    def first_text(row, fields):
        for field in fields:
            value = str(row.get(field) or "").strip()
            if value:
                return value
        return ""

    positions = {"PG": "G", "SG": "G", "SF": "F", "PF": "F"}
    rosters = defaultdict(list)
    for row in rows:
        team = first_text(row, groups[0])
        name = first_text(row, groups[1])
        position = first_text(row, groups[2]).upper()
        if team and name:
            rosters[team].append({
                "name": name, "name_variants": player_name_variants(row),
                "height": row["height"], "position": positions.get(position, position),
            })
    if not rosters:
        raise ValueError(f"No SportsDataverse rosters found for season {season}.")
    return [{"team": team, "players": players} for team, players in rosters.items()]


def suffix_key(name):
    stem = re.sub(r"(?:[ ,]+)(?:jr|sr|ii|iii|iv|v)\.?$", "", name, flags=re.IGNORECASE)
    return name_key(stem)


def match_players(rosters, season_players, aliases):
    def school(name):
        return school_key(name, aliases)

    schools_by_key = defaultdict(set)
    index = defaultdict(set)
    display_index = defaultdict(set)
    roster_variants = defaultdict(set)
    for roster in rosters:
        team = school(roster["team"])
        schools_by_key[name_key(team)].add(team)
        for player in roster["players"]:
            name = (player.get("name") or "").strip()
            if name:
                key = name_key(name)
                roster_variants[team, suffix_key(name)].add(key)
                fields = (height_inches(player.get("height")), (player.get("position") or "").strip().upper())
                index[team, key].add(fields)
                for variant in player.get("name_variants", ()):
                    variant_key = name_key(variant)
                    if variant_key and variant_key != key:
                        display_index[team, variant_key].add(fields)

    def roster_school(name):
        team = school(name)
        candidates = schools_by_key.get(name_key(team), set())
        if team in candidates:
            return team
        return next(iter(candidates)) if len(candidates) == 1 else None

    season_variants = defaultdict(set)
    for player in season_players:
        team, name = player["team"].strip(), player["player"].strip()
        season_variants[roster_school(team), suffix_key(name)].add(name_key(name))

    rows = []
    for player in season_players:
        team, name = player["team"].strip(), player["player"].strip()
        if not team or not name:
            continue
        matched_school = roster_school(team)
        key = name_key(name)
        candidates = index.get((matched_school, key)) or display_index.get((matched_school, key), set())
        suffix = suffix_key(name)
        if not candidates and matched_school is not None:
            alt = roster_variants.get((matched_school, suffix), set())
            if len(alt) == len(season_variants[matched_school, suffix]) == 1:
                other = next(iter(alt))
                if key == suffix or other == suffix:
                    candidates = index[matched_school, other]
        height_values = {height for height, _ in candidates if height is not None}
        positions = {position for _, position in candidates if position}
        height = next(iter(height_values)) if len(height_values) == 1 else None
        position = next(iter(positions)) if len(positions) == 1 else ""
        if matched_school is None:
            issue = "school not matched"
        elif not candidates:
            issue = "player not matched"
        elif len(height_values) > 1 or len(positions) > 1:
            issue = "conflicting roster fields"
        elif height is None and not position:
            issue = "source missing height and position"
        elif height is None:
            issue = "source missing height"
        elif not position:
            issue = "source missing position"
        else:
            issue = "complete"
        rows.append({"team": team, "player": name, "height": height, "position": position, "coverage": issue})
    return rows


def preserve_previous_heights(rows, previous_path):
    if not previous_path.is_file():
        return 0
    old_heights = defaultdict(set)
    with previous_path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if not {"team", "player", "height"}.issubset(reader.fieldnames or ()):
            raise ValueError(f"{previous_path.name} requires team, player, and height columns.")
        for row in reader:
            height = height_inches(row["height"])
            if height is not None:
                key = (team_key(row["team"]), name_key(row["player"]))
                old_heights[key].add(height)
    recovered = 0
    for row in rows:
        key = (team_key(row["team"]), name_key(row["player"]))
        choices = old_heights.get(key, set())
        if row["height"] is None and len(choices) == 1:
            row["height"] = next(iter(choices))
            row["coverage"] = "height retained from previous roster"
            recovered += 1
    return recovered


def describe_source(label, rosters, matched):
    players = [player for roster in rosters for player in roster["players"]]
    valid = sum(height_inches(player["height"]) is not None for player in players)
    heights = sum(row["height"] is not None for row in matched)
    print(f"{label}: {len(rosters):,} schools, {valid:,}/{len(players):,} usable source heights, {heights:,} matched heights.")
    if not heights:
        issues = Counter(row["coverage"] for row in matched)
        print("  Match results:", ", ".join(f"{issue}: {count:,}" for issue, count in issues.most_common()))
        print("  Example roster school labels:", ", ".join(roster["team"] for roster in rosters[:8]) or "none")
        if not valid:
            examples = list(dict.fromkeys(repr(player["height"]) for player in players))
            print("  Example raw height values:", ", ".join(examples[:5]) or "none")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--season", type=int, default=2027)
    parser.add_argument("--players", type=Path, help="Path to Agrest player_season_stats.csv")
    parser.add_argument("--input", type=Path, help="Use a local SportsDataverse roster Parquet")
    parser.add_argument("--player-core", action="store_true", help="Fill blank heights from the SportsDataverse ESPN player core feed")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--previous-roster", type=Path, help="Retain known heights from a previously generated roster CSV")
    args = parser.parse_args()
    players = args.players or Path(f"sportsdataverse_pbp/mbb/{args.season}/player_season_stats.csv")
    output = args.output or Path(f"player_roster_{args.season}.csv")
    try:
        with players.open(encoding="utf-8-sig", newline="") as file:
            season_players = list(csv.DictReader(file))
        aliases = aliases_for(args.season)
        rosters, player_core = read_rosters(
            args.season, args.input, player_core=args.player_core,
            season_players=season_players, aliases=aliases,
        )
        rows = match_players(rosters, season_players, aliases)
        describe_source("SportsDataverse roster", rosters, rows)
        if args.player_core:
            bio_rows = match_players(player_core, season_players, aliases)
            describe_source("SportsDataverse player_core", player_core, bio_rows)
            print(f"SportsDataverse player_core filled {fill_missing_heights(rows, bio_rows):,} blank heights.")
        if args.previous_roster:
            retained = preserve_previous_heights(rows, args.previous_roster)
            print(f"Retained {retained:,} heights from {args.previous_roster}.")
        if not any(row["height"] is not None for row in rows):
            raise ValueError("No roster heights matched. The existing roster CSV was preserved.")
        with NamedTemporaryFile(dir=output.parent, delete=False, mode="w", newline="", encoding="utf-8-sig") as file:
            temporary = Path(file.name)
            writer = csv.DictWriter(file, fieldnames=["team", "player", "height", "position", "coverage"])
            writer.writeheader()
            writer.writerows(rows)
        try:
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Saved {output} using SportsDataverse ESPN rosters.")
    for label, group in [("All D-I", rows), ("Illinois", [r for r in rows if team_key(r["team"]) == "illinois"])]:
        heights = sum(row["height"] is not None for row in group)
        complete = sum(row["height"] is not None and bool(row["position"]) for row in group)
        print(f"{label}: {heights:,}/{len(group):,} matched heights, {complete:,} with height and position")
        issues = Counter(row["coverage"] for row in group if row["coverage"] != "complete")
        for issue, count in issues.most_common():
            print(f"  {issue}: {count:,}")
    schools = Counter(row["team"] for row in rows if row["coverage"] == "school not matched")
    if schools:
        print("Largest unmatched schools:", ", ".join(f"{name} ({count})" for name, count in schools.most_common(10)))


if __name__ == "__main__":
    main()
