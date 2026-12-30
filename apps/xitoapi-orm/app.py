import os
from typing import Dict, List, Optional

from xitoapi import BaseModel, HTTPException, JSON, Response, XitoAPI
from xitosql import BelongsTo, Database, Field, Model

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

Model.use(db)

app = XitoAPI()


class Author(Model):
    id: int = Field(primary_key=True)
    username: str
    created_at: Optional[str]
    updated_at: Optional[str]


class Chirp(Model):
    id: int = Field(primary_key=True)
    text: str
    author_id: int
    created_at: Optional[str]
    updated_at: Optional[str]

    author: Optional[Author] = BelongsTo(model=Author, local_key="author_id", foreign_key="id")


class AuthorOut(BaseModel):
    id: int
    username: str
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class ChirpOut(BaseModel):
    id: int
    text: str
    author_id: int
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    author: AuthorOut


def _iso(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    if len(raw) >= 19 and raw[10] == " ":
        return raw[:10] + "T" + raw[11:19] + "Z"
    return raw


def _author(chirp: Chirp) -> Author:
    author = chirp.author
    assert author is not None
    return author


def _chirp_out(chirp: Chirp) -> ChirpOut:
    author = _author(chirp)
    return ChirpOut(
        id=chirp.id,
        text=chirp.text,
        author_id=chirp.author_id,
        created_at=_iso(chirp.created_at),
        updated_at=_iso(chirp.updated_at),
        author=AuthorOut(
            id=author.id,
            username=author.username,
            created_at=_iso(author.created_at),
            updated_at=_iso(author.updated_at),
        ),
    )


def _json_str(value: Optional[str]) -> JSON:
    return JSON(value) if value is not None else JSON(None)


def _json_int(value: Optional[int]) -> JSON:
    return JSON(value) if value is not None else JSON(None)


def _chirp_json(chirp: Chirp) -> Dict[str, JSON]:
    author = _author(chirp)
    author_json: Dict[str, JSON] = {
        "id": JSON(author.id),
        "username": JSON(author.username),
        "created_at": _json_str(_iso(author.created_at)),
        "updated_at": _json_str(_iso(author.updated_at)),
    }
    return {
        "id": JSON(chirp.id),
        "text": JSON(chirp.text),
        "author_id": JSON(chirp.author_id),
        "created_at": _json_str(_iso(chirp.created_at)),
        "updated_at": _json_str(_iso(chirp.updated_at)),
        "author": JSON(author_json),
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

    feed = Chirp.query().with_(Chirp.author).order_by("id", "desc").limit(PER_PAGE).offset(offset)
    total = await feed.count()
    last_page = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    chirps = await feed.get()

    data: List[Dict[str, JSON]] = [_chirp_json(chirp) for chirp in chirps]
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
async def show_chirp(chirp_id: int) -> ChirpOut:
    chirp = await Chirp.query().with_(Chirp.author).where("id", chirp_id).first()
    if chirp is None:
        raise HTTPException(404, "Not Found")
    return _chirp_out(chirp)


if __name__ == "__main__":
    app.run(
        host=_env("HOST", "127.0.0.1"),
        port=int(_env("PORT", "8000")),
        workers=int(_env("WORKERS", "1")),
    )
