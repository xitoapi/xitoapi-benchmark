import asyncio
import os
import ssl
from datetime import datetime
from typing import List, Optional

from fastapi import Depends, FastAPI, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field as PydanticField
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import joinedload
from sqlmodel import Field, Relationship, SQLModel, select

PER_PAGE = 50


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


APP_URL = _env("APP_URL", "http://127.0.0.1:8000").rstrip("/")
DB_HOST = _env("DB_HOST", "127.0.0.1")
DB_PORT = int(_env("DB_PORT", "3306"))
DB_USER = _env("DB_USER", "root")
DB_PASSWORD = _env("DB_PASSWORD", "")
DB_DATABASE = _env("DB_DATABASE", "chirper")
DB_MAX_CONNECTIONS = int(_env("DB_MAX_CONNECTIONS", "20"))
DB_SSL = _env("DB_SSL", "true").lower() not in ("0", "false", "no")

DATABASE_URL = f"mysql+aiomysql://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_DATABASE}"

connect_args = {}
if DB_SSL:
    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode = ssl.CERT_NONE
    connect_args["ssl"] = ssl_ctx

engine = create_async_engine(
    DATABASE_URL,
    pool_size=DB_MAX_CONNECTIONS,
    max_overflow=0,
    pool_pre_ping=False,
    isolation_level="AUTOCOMMIT",
    pool_reset_on_return=None,
    skip_autocommit_rollback=True,
    connect_args=connect_args,
)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Author(SQLModel, table=True):
    __tablename__ = "authors"

    id: Optional[int] = Field(default=None, primary_key=True)
    username: str
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class Chirp(SQLModel, table=True):
    __tablename__ = "chirps"

    id: Optional[int] = Field(default=None, primary_key=True)
    text: str
    author_id: int = Field(foreign_key="authors.id")
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    author: Optional[Author] = Relationship()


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


class PageLink(BaseModel):
    url: Optional[str] = None
    label: str
    page: Optional[int] = None
    active: bool


class ChirpPage(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    current_page: int
    data: List[ChirpOut]
    first_page_url: str
    from_: Optional[int] = PydanticField(default=None, alias="from")
    last_page: int
    last_page_url: str
    links: List[PageLink]
    next_page_url: Optional[str] = None
    path: str
    per_page: int
    prev_page_url: Optional[str] = None
    to: Optional[int] = None
    total: int


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _serialize_chirp(chirp: Chirp) -> ChirpOut:
    author = chirp.author
    assert author is not None and author.id is not None and chirp.id is not None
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


def _page_url(base_path: str, page_num: int) -> str:
    return f"{base_path}?page={page_num}"


def _build_links(base_path: str, current_page: int, last_page: int) -> List[PageLink]:
    prev_page = current_page - 1 if current_page > 1 else None
    next_page = current_page + 1 if current_page < last_page else None
    links = [
        PageLink(
            url=_page_url(base_path, prev_page) if prev_page is not None else None,
            label="&laquo; Previous",
            page=prev_page,
            active=False,
        )
    ]
    for p in range(1, last_page + 1):
        links.append(
            PageLink(
                url=_page_url(base_path, p),
                label=str(p),
                page=p,
                active=p == current_page,
            )
        )
    links.append(
        PageLink(
            url=_page_url(base_path, next_page) if next_page is not None else None,
            label="Next &raquo;",
            page=next_page,
            active=False,
        )
    )
    return links


_pool_sem = asyncio.Semaphore(DB_MAX_CONNECTIONS)


async def get_session():
    async with _pool_sem:
        async with async_session() as session:
            yield session


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/up")
async def up() -> Response:
    return Response(content="", status_code=200)


@app.get("/api/v1/chirps", response_model=ChirpPage, response_model_by_alias=True)
async def list_chirps(page: int = 1, session: AsyncSession = Depends(get_session)) -> ChirpPage:
    current_page = page if page >= 1 else 1
    offset = (current_page - 1) * PER_PAGE

    total = (await session.execute(select(func.count()).select_from(Chirp))).scalar_one()
    last_page = max(1, (total + PER_PAGE - 1) // PER_PAGE)

    stmt = (
        select(Chirp)
        .options(joinedload(Chirp.author))
        .order_by(Chirp.id.desc())
        .limit(PER_PAGE)
        .offset(offset)
    )
    chirps = (await session.execute(stmt)).scalars().all()
    data = [_serialize_chirp(chirp) for chirp in chirps]

    base_path = f"{APP_URL}/api/v1/chirps"
    item_from = offset + 1 if data else None
    item_to = offset + len(data) if data else None
    prev_url = _page_url(base_path, current_page - 1) if current_page > 1 else None
    next_url = _page_url(base_path, current_page + 1) if current_page < last_page else None

    return ChirpPage(
        current_page=current_page,
        data=data,
        first_page_url=_page_url(base_path, 1),
        from_=item_from,
        last_page=last_page,
        last_page_url=_page_url(base_path, last_page),
        links=_build_links(base_path, current_page, last_page),
        next_page_url=next_url,
        path=base_path,
        per_page=PER_PAGE,
        prev_page_url=prev_url,
        to=item_to,
        total=total,
    )


@app.get("/api/v1/chirps/{chirp_id}", response_model=ChirpOut)
async def show_chirp(chirp_id: int, session: AsyncSession = Depends(get_session)) -> ChirpOut:
    stmt = select(Chirp).options(joinedload(Chirp.author)).where(Chirp.id == chirp_id)
    chirp = (await session.execute(stmt)).scalars().first()
    if chirp is None:
        raise HTTPException(status_code=404, detail="Not Found")
    return _serialize_chirp(chirp)
