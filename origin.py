from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from team_schedule import router as team_schedule_router
from projection_routes import router as projection_router
from site_navbar import install_site_navbar
from cutline_routes import router as cutline_router
from fastapi.responses import RedirectResponse

CORE_DIR = Path(__file__).resolve().parent

app = FastAPI()

@app.get("/")
def home():
    return RedirectResponse("/core.html", status_code=307)

@app.get("/core.html", include_in_schema=False)
def core_page():
    return FileResponse(CORE_DIR / "core.html", media_type="text/html")


@app.get("/team_stats.csv", include_in_schema=False)
def core_team_stats():
    csv_path = CORE_DIR / "sportsdataverse_pbp" / "mbb" / "2027" / "team_season_stats.csv"
    return FileResponse(csv_path, media_type="text/csv")

app.include_router(team_schedule_router)

@app.get("/team/{team}", include_in_schema=False)
def team_page(team: str):
    return FileResponse(
        Path(__file__).with_name("team.html"),
        media_type="text/html",
    )

@app.get("/team_stats.html", include_in_schema=False)
def team_stats_page():
    return FileResponse(CORE_DIR / "team_stats.html")

@app.get("/team_stat_splits.csv", include_in_schema=False)
def team_stat_splits_csv():
    path = CORE_DIR / "team_stat_splits.csv"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Team stat splits export is missing.")
    return FileResponse(path, media_type="text/csv")

@app.get("/player_stats.csv", include_in_schema=False)
def player_stats_csv():
    path = CORE_DIR / "player_stats.csv"
    print(path.resolve(), flush=True)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Player stats export is missing.")
    return FileResponse(path, media_type="text/csv")

@app.get("/player_stats.html", include_in_schema=False)
def player_stats_page():
    path = CORE_DIR / "player_stats.html"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Player stats HTML file is missing.")
    return FileResponse(path, media_type="text/html")

app.include_router(projection_router)

install_site_navbar(app)

app.include_router(cutline_router)