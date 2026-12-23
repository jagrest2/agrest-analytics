
import sqlite3

from fastapi import APIRouter, HTTPException

from app.bracketology.br_db import DB_PATH

router = APIRouter(
    prefix="/api/bracketology",
    tags=["Bracketology"]
)


def get_edition_data(edition_id: int, published_only: bool = True):
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row

    try:
        edition = connection.execute("""
            SELECT
                e.edition_id,
                e.edition_name,
                e.publication_date,
                e.status,
                f.season,
                f.format_id
            FROM bracket_editions e
            JOIN bracket_formats f
                ON f.format_id = e.format_id
            WHERE e.edition_id = ?
        """, (edition_id,)).fetchone()

        if edition is None:
            raise HTTPException(
                status_code=404,
                detail="Bracket edition not found."
            )

        if published_only and edition["status"] != "published":
            raise HTTPException(
                status_code=404,
                detail="Published bracket edition not found."
            )

        slots = connection.execute("""
            SELECT
                s.slot_id,
                s.region,
                s.round_number,
                s.seed,
                s.game_number,
                s.slot_position,
                s.feeds_into_slot_id,
                s.feeds_into_position,
                s.is_opening_round,
                t.team_id,
                t.team_name,
                t.abbreviation,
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
                s.round_number,
                s.region,
                s.game_number,
                s.slot_position
        """, (edition_id, edition["format_id"])).fetchall()

        return {
            "edition": {
                "edition_id": edition["edition_id"],
                "edition_name": edition["edition_name"],
                "publication_date": edition["publication_date"],
                "status": edition["status"],
                "season": edition["season"],
            },
            "positions": [
                {
                    "slot_id": slot["slot_id"],
                    "region": slot["region"],
                    "round_number": slot["round_number"],
                    "seed": slot["seed"],
                    "game_number": slot["game_number"],
                    "slot_position": slot["slot_position"],
                    "feeds_into_slot_id": slot["feeds_into_slot_id"],
                    "feeds_into_position": slot["feeds_into_position"],
                    "is_opening_round": bool(
                        slot["is_opening_round"]
                    ),
                    "team": (
                        {
                            "team_id": slot["team_id"],
                            "name": slot["team_name"],
                            "abbreviation": slot["abbreviation"],
                        }
                        if slot["team_id"] is not None
                        else None
                    ),
                    "bid_type": slot["bid_type"],
                    "notes": slot["notes"],
                }
                for slot in slots
            ],
        }

    finally:
        connection.close()


@router.get("/editions")
def list_published_editions():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row

    try:
        editions = connection.execute("""
            SELECT
                edition_id,
                edition_name,
                publication_date,
                published_at
            FROM bracket_editions
            WHERE status = 'published'
            ORDER BY publication_date DESC, edition_id DESC
        """).fetchall()

        return {
            "editions": [dict(edition) for edition in editions]
        }

    finally:
        connection.close()


@router.get("/editions/{edition_id}")
def get_published_bracket(edition_id: int):
    return get_edition_data(
        edition_id,
        published_only=True
    )
