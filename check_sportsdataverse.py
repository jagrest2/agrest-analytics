from pathlib import Path

import polars as pl
from sportsdataverse.mbb import load_ncaa_mbb_pbp
from sportsdataverse.wbb import load_ncaa_wbb_pbp

season = 2027
output_dir = Path("pbp/cbb_play_by_play")
output_dir.mkdir(parents=True, exist_ok=True)

feeds = [
    ("mbb", load_ncaa_mbb_pbp, "6649078"),
    ("wbb", load_ncaa_wbb_pbp, "6626579"),
]

for league, load_pbp, contest_id in feeds:
    plays = load_pbp(seasons=season)

    if plays.is_empty():
        print(f"{league.upper()} | No plays returned for {season}")
        continue

    output_file = output_dir / f"ncaa_{league}_pbp_{season}.parquet"
    plays.write_parquet(output_file)

    game = plays.filter(pl.col("contest_id").cast(pl.String) == contest_id)
    print(f"\n{league.upper()} | {plays.height:,} plays saved to {output_file}")
    print(f"Contest {contest_id} | {game.height:,} plays found")

    if not game.is_empty():
        print(
            game.select(
                "period", "clock", "event_description", "away_score", "home_score"
            ).tail(5)
        )
