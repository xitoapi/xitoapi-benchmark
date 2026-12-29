import os
from typing import Dict, List, Optional

from xitoapi import BaseModel, HTTPException, JSON, Response, XitoAPI
from xitosql import Database

PER_PAGE = 50


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


APP_URL = _env("APP_URL", "http://127.0.0.1:8000").rstrip("/")

db = Database(
    host=_env("DB_HOST", "127.0.0.1"),
    port=int(_env("DB_PORT", "3306")),
    user=_env("DB_USER", "root"),
    password=_env("DB_PASSWORD", ""),
    database=_env("DB_DATABASE", "chirper"),
    pool_size=int(_env("DB_MAX_CONNECTIONS", "20")),
)

app = XitoAPI()


class Author(BaseModel):
    id: int
    username: str
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class Chirp(BaseModel):
    id: int
    text: str
    author_id: int
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    author: Author


def _iso(row, col: str) -> Optional[str]:
    if row.is_null(col):
        return None
    raw = row.get_str(col)
    if len(raw) >= 19 and raw[10] == " ":
        return raw[:10] + "T" + raw[11:19] + "Z"
    return raw


def _row_to_chirp(row) -> Chirp:
    author = Author(
        id=row.get_int("a_id"),
        username=row.get_str("a_username"),
        created_at=_iso(row, "a_created_at"),
        updated_at=_iso(row, "a_updated_at"),
    )
    return Chirp(
        id=row.get_int("id"),
        text=row.get_str("text"),
        author_id=row.get_int("author_id"),
        created_at=_iso(row, "created_at"),
        updated_at=_iso(row, "updated_at"),
        author=author,
    )


def _json_str(value: Optional[str]) -> JSON:
    return JSON(value) if value is not None else JSON(None)


def _json_int(value: Optional[int]) -> JSON:
    return JSON(value) if value is not None else JSON(None)


def _row_to_chirp_json(row) -> Dict[str, JSON]:
    author: Dict[str, JSON] = {
        "id": JSON(row.get_int("a_id")),
        "username": JSON(row.get_str("a_username")),
        "created_at": _json_str(_iso(row, "a_created_at")),
        "updated_at": _json_str(_iso(row, "a_updated_at")),
    }
    return {
        "id": JSON(row.get_int("id")),
        "text": JSON(row.get_str("text")),
        "author_id": JSON(row.get_int("author_id")),
        "created_at": _json_str(_iso(row, "created_at")),
        "updated_at": _json_str(_iso(row, "updated_at")),
        "author": JSON(author),
    }


def _page_url(base_path: str, page_num: int) -> str:
    return f"{base_path}?page={page_num}"


def _build_links(base_path: str, current_page: int, last_page: int) -> List[Dict[str, JSON]]:
    links: List[Dict[str, JSON]] = []
    prev_page = current_page - 1 if current_page > 1 else None
    links.append({
        "url": JSON(_page_url(base_path, prev_page)) if prev_page is not None else JSON(None),
        "label": JSON("&laquo; Previous"),
        "page": JSON(prev_page) if prev_page is not None else JSON(None),
        "active": JSON(False),
    })
    for p in range(1, last_page + 1):
        links.append({
            "url": JSON(_page_url(base_path, p)),
            "label": JSON(str(p)),
            "page": JSON(p),
            "active": JSON(p == current_page),
        })
    next_page = current_page + 1 if current_page < last_page else None
    links.append({
        "url": JSON(_page_url(base_path, next_page)) if next_page is not None else JSON(None),
        "label": JSON("Next &raquo;"),
        "page": JSON(next_page) if next_page is not None else JSON(None),
        "active": JSON(False),
    })
    return links


@app.get("/up")
async def up() -> Response:
    return Response(content="", status_code=200)


@app.get("/api/v1/chirps")
async def list_chirps(page: int = 1) -> Dict[str, JSON]:
    current_page = page if page >= 1 else 1
    offset = (current_page - 1) * PER_PAGE

    count_rows = await db.fetch("SELECT COUNT(*) AS total FROM chirps")
    total = count_rows[0].get_int("total") if count_rows else 0
    last_page = max(1, (total + PER_PAGE - 1) // PER_PAGE)

    rows = await db.fetch(
        "SELECT c.id, c.text, c.author_id, c.created_at, c.updated_at, "
        "a.id AS a_id, a.username AS a_username, a.created_at AS a_created_at, a.updated_at AS a_updated_at "
        "FROM chirps c INNER JOIN authors a ON a.id = c.author_id "
        "ORDER BY c.id DESC LIMIT ? OFFSET ?",
        PER_PAGE,
        offset,
    )

    data: List[Dict[str, JSON]] = [_row_to_chirp_json(row) for row in rows]
    base_path = f"{APP_URL}/api/v1/chirps"
    item_from = offset + 1 if data else None
    item_to = offset + len(data) if data else None
    prev_url = _page_url(base_path, current_page - 1) if current_page > 1 else None
    next_url = _page_url(base_path, current_page + 1) if current_page < last_page else None

    return {
        "current_page": JSON(current_page),
        "data": JSON(data),
        "first_page_url": JSON(_page_url(base_path, 1)),
        "from": _json_int(item_from),
        "last_page": JSON(last_page),
        "last_page_url": JSON(_page_url(base_path, last_page)),
        "links": JSON(_build_links(base_path, current_page, last_page)),
        "next_page_url": _json_str(next_url),
        "path": JSON(base_path),
        "per_page": JSON(PER_PAGE),
        "prev_page_url": _json_str(prev_url),
        "to": _json_int(item_to),
        "total": JSON(total),
    }


@app.get("/api/v1/chirps/{chirp_id}")
async def show_chirp(chirp_id: int) -> Chirp:
    rows = await db.fetch(
        "SELECT c.id, c.text, c.author_id, c.created_at, c.updated_at, "
        "a.id AS a_id, a.username AS a_username, a.created_at AS a_created_at, a.updated_at AS a_updated_at "
        "FROM chirps c INNER JOIN authors a ON a.id = c.author_id "
        "WHERE c.id = ?",
        chirp_id,
    )
    if not rows:
        raise HTTPException(404, "Not Found")
    return _row_to_chirp(rows[0])


if __name__ == "__main__":
    app.run(
        host=_env("HOST", "127.0.0.1"),
        port=int(_env("PORT", "8000")),
        workers=int(_env("WORKERS", "1")),
    )
