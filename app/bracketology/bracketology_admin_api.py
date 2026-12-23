import os
import sqlite3
import secrets

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel

try:
    from .br_db import DB_PATH
except ImportError:
    from app.bracketology.br_db import DB_PATH


router = APIRouter(
    prefix="/api/bracketology/admin",
    tags=["Bracketology Admin"]
)

security = HTTPBasic(auto_error=False)


def require_admin(
    credentials: HTTPBasicCredentials = Depends(security)
):
    expected_username = os.getenv("BRACKETOLOGY_ADMIN_USER")
    expected_password = os.getenv("BRACKETOLOGY_ADMIN_PASSWORD")

    if not expected_username or not expected_password:
        raise HTTPException(
            status_code=503,
            detail="Admin credentials are not configured."
        )

    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail="Admin login required.",
            headers={"WWW-Authenticate": "Basic"},
        )

    username_ok = secrets.compare_digest(
        credentials.username,
        expected_username
    )

    password_ok = secrets.compare_digest(
        credentials.password,
        expected_password
    )

    if not (username_ok and password_ok):
        raise HTTPException(
            status_code=401,
            detail="Incorrect admin credentials.",
            headers={"WWW-Authenticate": "Basic"},
        )

    return credentials.username


class PickUpdate(BaseModel):
    team_id: int
    bid_type: str | None = None
    notes: str | None = None


@router.get("/editions")
def list_draft_editions(
    admin: str = Depends(require_admin)
):
    with sqlite3.connect(DB_PATH) as connection:
        connection.row_factory = sqlite3.Row

        editions = connection.execute("""
            SELECT
                edition_id,
                edition_name,
                publication_date,
                status,
                format_id
            FROM bracket_editions
            WHERE status = 'draft'
            ORDER BY publication_date DESC, edition_id DESC
        """).fetchall()

    return {"editions": [dict(row) for row in editions]}


@router.get("/teams")
def list_admin_teams(
    admin: str = Depends(require_admin)
):
    with sqlite3.connect(DB_PATH) as connection:
        connection.row_factory = sqlite3.Row

        teams = connection.execute("""
            SELECT team_id, team_name, abbreviation
            FROM bracket_teams
            WHERE active = 1
            ORDER BY team_name
        """).fetchall()

    return {"teams": [dict(row) for row in teams]}


@router.get("/editions/{edition_id}/slots")
def list_draft_slots(
    edition_id: int,
    admin: str = Depends(require_admin)
):
    with sqlite3.connect(DB_PATH) as connection:
        connection.row_factory = sqlite3.Row

        edition = connection.execute("""
            SELECT format_id, status
            FROM bracket_editions
            WHERE edition_id = ?
        """, (edition_id,)).fetchone()

        if edition is None or edition["status"] != "draft":
            raise HTTPException(
                status_code=404,
                detail="Draft edition not found."
            )

        slots = connection.execute("""
            SELECT
                s.slot_id,
                s.region,
                s.round_number,
                s.seed,
                s.game_number,
                s.slot_position,
                s.is_opening_round,
                t.team_id,
                t.team_name,
                p.bid_type,
                p.notes
            FROM bracket_slots s
            LEFT JOIN bracket_picks p
                ON p.slot_id = s.slot_id
                AND p.edition_id = ?
            LEFT JOIN bracket_teams t
                ON t.team_id = p.team_id
            WHERE s.format_id = ?
            ORDER BY
                s.region,
                s.round_number,
                s.game_number,
                s.slot_position
        """, (edition_id, edition["format_id"])).fetchall()

    return {"slots": [dict(row) for row in slots]}


@router.put("/editions/{edition_id}/slots/{slot_id}")
def update_draft_pick(
    edition_id: int,
    slot_id: str,
    pick: PickUpdate,
    admin: str = Depends(require_admin)
):
    if pick.bid_type not in (None, "AQ", "AL"):
        raise HTTPException(
            status_code=400,
            detail="bid_type must be AQ, AL, or null."
        )

    with sqlite3.connect(DB_PATH) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.row_factory = sqlite3.Row

        edition = connection.execute("""
            SELECT format_id, status
            FROM bracket_editions
            WHERE edition_id = ?
        """, (edition_id,)).fetchone()

        if edition is None or edition["status"] != "draft":
            raise HTTPException(
                status_code=404,
                detail="Draft edition not found."
            )

        slot = connection.execute("""
            SELECT slot_id, region, seed
            FROM bracket_slots
            WHERE format_id = ? AND slot_id = ?
        """, (edition["format_id"], slot_id)).fetchone()

        if slot is None:
            raise HTTPException(
                status_code=404,
                detail="Bracket slot not found."
            )

        team = connection.execute("""
            SELECT team_id
            FROM bracket_teams
            WHERE team_id = ? AND active = 1
        """, (pick.team_id,)).fetchone()

        if team is None:
            raise HTTPException(
                status_code=404,
                detail="Active team not found."
            )

        existing_pick = connection.execute("""
            SELECT 1
            FROM bracket_picks
            WHERE edition_id = ? AND slot_id = ?
        """, (edition_id, slot_id)).fetchone()

        if existing_pick is None:
            raise HTTPException(
                status_code=404,
                detail="Pick record not found for this slot."
            )

        connection.execute("""
            UPDATE bracket_picks
            SET team_id = ?,
                region = ?,
                seed = ?,
                bid_type = ?,
                notes = ?
            WHERE edition_id = ? AND slot_id = ?
        """, (
            pick.team_id,
            slot["region"],
            slot["seed"],
            pick.bid_type,
            pick.notes,
            edition_id,
            slot_id
        ))

        connection.commit()

    return {
        "message": "Draft prediction updated.",
        "edition_id": edition_id,
        "slot_id": slot_id,
        "team_id": pick.team_id
    }
