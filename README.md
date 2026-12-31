# Project 1 — Local Cache Lab

FastAPI reads products from PostgreSQL and keeps short-lived copies in Memcached. Docker Compose runs one container for each service. Only FastAPI is published to the host; you can run the Memcached exercises from inside the API container.

## Start the lab

From `Project1`:

```sh
docker compose up --build --wait
```

Open [Swagger UI](http://127.0.0.1:8000/docs). The database starts with products `1` (keyboard), `2` (mouse), and `3` (hub). If port 8000 is taken, run `export HTTP_PORT=8001` in your shell before starting Compose and use 8001 in the host URLs below.

## 1. See a cache miss, a hit, and an invalidation

```sh
curl -si -X DELETE http://127.0.0.1:8000/products/1/cache
curl -si http://127.0.0.1:8000/products/1
curl -si http://127.0.0.1:8000/products/1
curl -s  http://127.0.0.1:8000/cache/stats
```

Look for `X-Cache: MISS` on the first GET and `X-Cache: HIT` on the second. On a miss, the API reads PostgreSQL and calls `set` on `product:1`. On a hit, it returns the cached value without querying PostgreSQL. The stats counters belong to the Memcached instance, so they also count requests made by the exercises.

Change the price while the old value is still cached:

```sh
curl -si -X PATCH http://127.0.0.1:8000/products/1 \
  -H 'Content-Type: application/json' \
  -d '{"price_cents":8299}'
curl -si http://127.0.0.1:8000/products/1
curl -si http://127.0.0.1:8000/products/1
```

The next GET is a miss with the new price; the one after that is a hit. `PATCH` changes PostgreSQL and invalidates the cache key. The manual `DELETE /products/1/cache` endpoint deletes only the cached copy and can be called repeatedly.

## 2. Try Memcached commands and TTL

```sh
docker compose exec api python -m lab demo
```

- `get` returns a value or a miss. `set` stores a value whether or not its key exists.
- `add` stores a value only if its key is absent. `delete` removes the key.
- `incr` and `decr` adjust an existing unsigned integer stored as decimal text. A missing counter stays missing, and `decr` floors at zero.
- The demo writes a key with a three-second TTL, then shows that the key is no longer returned. Cache hits do not extend a key's TTL.

Product entries default to a 30-second TTL. To see the product API refill an expired key, set a five-second TTL and read the same product three times:

```sh
CACHE_TTL_SECONDS=5 docker compose up -d --wait
curl -si -X DELETE http://127.0.0.1:8000/products/2/cache
curl -si http://127.0.0.1:8000/products/2
curl -si http://127.0.0.1:8000/products/2
sleep 6
curl -si http://127.0.0.1:8000/products/2
```

Expect `MISS`, `HIT`, `MISS`. Run `docker compose up -d --wait` without the override to restore the default TTL.

## 3. Force an eviction

```sh
docker compose exec api python -m lab eviction
docker compose exec api python -m lab stats
```

Memcached has an 8 MiB item-memory budget by default. The exercise writes equal-sized items to pressure one slab class. It reports the increase in `evictions` and checks that its oldest key disappeared even though that key had no TTL. The filler keys expire after five minutes, and this exercise may evict other lab entries. `limit_maxbytes` is the item-memory budget, not the container's total RAM usage. Try another budget with `MEMCACHED_MEMORY_MB=16 docker compose up -d --wait`, then rerun the exercise.

## 4. Compare cold and warm GET latency

```sh
docker compose exec api python -m lab benchmark --requests 50
```

Each pair invalidates one key, times a `MISS`, then times a `HIT` for the same product over the same HTTP connection. Invalidation is not timed. The command checks every `X-Cache` header and reports the median and p95 for each group. Here *cold* means cold in Memcached, not a cold PostgreSQL server. The database is local and the payload is small, so the gap may vary.

## Checks and cleanup

```sh
docker compose exec api python -m checks
docker compose down
```

The checks cover hits, misses, stats, expiration, manual invalidation, price updates, and invalid input. Run them separately from the other exercises. `docker compose down` keeps the PostgreSQL data; `docker compose down --volumes` deletes it and lets the next startup reseed the original prices.

To see cache failure behavior, run `docker compose stop memcached` and GET an existing product. The API returns the PostgreSQL result with `X-Cache: BYPASS`. A price update returns `503` and rolls back if the API cannot confirm invalidation. Bring the cache back with `docker compose start memcached`.

The lab runs one API worker and serializes fills, price changes, and invalidations for the same product within that process. This keeps a concurrent miss from restoring an old value after a write. The lock does not coordinate across multiple workers or external database writers.
