import os
from contextlib import asynccontextmanager
from threading import Lock
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path, Request, Response
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field, ValidationError
from pymemcache.client.base import PooledClient
from pymemcache.exceptions import MemcacheError

CACHE_SERVER = (
    os.getenv("MEMCACHED_HOST", "memcached"),
    int(os.getenv("MEMCACHED_PORT", "11211")),
)
CACHE_TTL_SECONDS = int(os.getenv("CACHE_TTL_SECONDS", "30"))
if not 1 <= CACHE_TTL_SECONDS <= 30 * 24 * 60 * 60:
    raise ValueError("CACHE_TTL_SECONDS must be between 1 second and 30 days")

STATS_FIELDS = (
    "uptime",
    "cmd_get",
    "cmd_set",
    "get_hits",
    "get_misses",
    "curr_items",
    "bytes",
    "limit_maxbytes",
    "evictions",
    "reclaimed",
)
CACHE_ERRORS = (OSError, MemcacheError)
MAX_PG_INT = 2_147_483_647
ProductId = Annotated[int, Path(ge=1, le=MAX_PG_INT)]

# The lab runs one Uvicorn worker. GET fills and writes for the same product
# take the same lock, so an older GET cannot repopulate the cache after a write.
product_locks = tuple(Lock() for _ in range(64))


class Product(BaseModel):
    id: int
    name: str
    price_cents: int


class PriceUpdate(BaseModel):
    price_cents: int = Field(strict=True, ge=0, le=MAX_PG_INT)


@asynccontextmanager
async def lifespan(app: FastAPI):
    with ConnectionPool(
        os.environ["DATABASE_URL"],
        kwargs={"row_factory": dict_row, "connect_timeout": 3},
        min_size=1,
        max_size=8,
        timeout=3,
        open=False,
    ) as db:
        db.wait(timeout=10)
        app.state.db = db
        app.state.cache = PooledClient(
            CACHE_SERVER,
            connect_timeout=0.25,
            timeout=0.25,
            max_pool_size=64,
            default_noreply=False,
        )
        try:
            yield
        finally:
            app.state.cache.close()


app = FastAPI(title="Local Cache Lab", lifespan=lifespan)


def product_key(product_id: int) -> str:
    return f"product:{product_id}"


def invalidate(cache: PooledClient, product_id: int) -> None:
    try:
        cache.delete(product_key(product_id))
    except CACHE_ERRORS as exc:
        raise HTTPException(503, "Memcached unavailable; could not invalidate") from exc


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=Product)
def get_product(product_id: ProductId, request: Request, response: Response):
    key = product_key(product_id)
    cache: PooledClient = request.app.state.cache
    with product_locks[product_id % len(product_locks)]:
        cache_status = "MISS"
        try:
            cached = cache.get(key)
            if cached is not None:
                product = Product.model_validate_json(cached)
                response.headers["X-Cache"] = "HIT"
                return product
        except ValidationError:
            # Replace an unparseable cached value with a fresh database result.
            pass
        except CACHE_ERRORS:
            cache_status = "BYPASS"

        with request.app.state.db.connection() as conn:
            row = conn.execute(
                "SELECT id, name, price_cents FROM products WHERE id = %s",
                (product_id,),
            ).fetchone()
        if row is None:
            raise HTTPException(
                404, "Product not found", headers={"X-Cache": cache_status}
            )

        product = Product.model_validate(row)
        if cache_status == "MISS":
            try:
                stored = cache.set(key, product.model_dump_json(), expire=CACHE_TTL_SECONDS)
                if not stored:
                    cache_status = "BYPASS"
            except CACHE_ERRORS:
                cache_status = "BYPASS"
        response.headers["X-Cache"] = cache_status
        return product


@app.patch("/products/{product_id}", response_model=Product)
def update_price(product_id: ProductId, update: PriceUpdate, request: Request):
    with product_locks[product_id % len(product_locks)]:
        with request.app.state.db.connection() as conn:
            row = conn.execute(
                """
                UPDATE products SET price_cents = %s WHERE id = %s
                RETURNING id, name, price_cents
                """,
                (update.price_cents, product_id),
            ).fetchone()
            if row is None:
                raise HTTPException(404, "Product not found")
            # If invalidation fails, the connection context rolls back the update.
            invalidate(request.app.state.cache, product_id)
        return row


@app.delete("/products/{product_id}/cache", status_code=204)
def clear_product_cache(product_id: ProductId, request: Request) -> Response:
    with product_locks[product_id % len(product_locks)]:
        invalidate(request.app.state.cache, product_id)
    return Response(status_code=204)


@app.get("/cache/stats")
def cache_stats(request: Request) -> dict[str, int]:
    try:
        stats = request.app.state.cache.stats()
    except CACHE_ERRORS as exc:
        raise HTTPException(503, "Memcached unavailable") from exc
    return {name: int(stats[name.encode()]) for name in STATS_FIELDS}
