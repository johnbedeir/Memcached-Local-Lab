import argparse
import json
import math
import time
from contextlib import closing
from http.client import HTTPConnection
from statistics import median
from uuid import uuid4

from pymemcache.client.base import Client

from app import CACHE_SERVER, STATS_FIELDS


def new_cache_client() -> Client:
    return Client(CACHE_SERVER, connect_timeout=2, timeout=2, default_noreply=False)


def run_demo() -> None:
    with closing(new_cache_client()) as cache:
        prefix = f"lab:demo:{uuid4().hex}"
        counter, expiring = f"{prefix}:counter", f"{prefix}:ttl"

        def show(command, actual, expected):
            print(f"{command:<36} {actual!r}")
            if actual != expected:
                raise RuntimeError(f"{command}: expected {expected!r}, got {actual!r}")

        try:
            show("get missing counter", cache.get(counter), None)
            show("set counter to 10", cache.set(counter, 10), True)
            show("get counter", cache.get(counter), b"10")
            show("add existing counter", cache.add(counter, 100), False)
            show("incr counter by 5", cache.incr(counter, 5), 15)
            show("decr counter by 30 (floor at 0)", cache.decr(counter, 30), 0)
            show("delete counter", cache.delete(counter), True)
            show("get deleted counter", cache.get(counter), None)
            show("incr missing counter", cache.incr(counter, 1), None)
            show("add missing counter", cache.add(counter, 4), True)
            show("get newly added counter", cache.get(counter), b"4")

            show("set ttl key for 3 seconds", cache.set(expiring, b"here", expire=3), True)
            show("get ttl key immediately", cache.get(expiring), b"here")
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline and cache.get(expiring) is not None:
                time.sleep(0.2)
            show("get ttl key after expiration", cache.get(expiring), None)
        finally:
            cache.delete_many([counter, expiring])


def run_eviction() -> None:
    with closing(new_cache_client()) as cache:
        prefix = f"lab:evict:{uuid4().hex}"
        victim = f"{prefix}:00000000"
        payload = b"x" * (64 * 1024)
        before = cache.stats()
        limit = int(before[b"limit_maxbytes"])
        count = limit // len(payload) + 32

        if not cache.set(victim, payload, expire=0, noreply=False):
            raise RuntimeError("Could not store the eviction test key")
        try:
            # Use equal-sized keys and values so that all writes pressure the
            # same slab class. Leave the first key idle and give it no TTL.
            for i in range(1, count + 1):
                if not cache.set(f"{prefix}:{i:08d}", payload, expire=300):
                    raise RuntimeError(f"Memcached rejected filler item {i}")
            after = cache.stats()
            delta = int(after[b"evictions"]) - int(before[b"evictions"])
            survived = cache.get(victim) is not None
            print(f"Memcached item memory limit: {limit / (1024 * 1024):g} MiB")
            print(f"Stored {count:,} filler items of {len(payload) // 1024} KiB each")
            print(f"Evictions: {before[b'evictions']} → {after[b'evictions']} (+{delta})")
            print(f"Bytes currently in items: {after[b'bytes']:,}")
            print(f"Oldest test key (no TTL): {'present' if survived else 'evicted'}")
            if delta <= 0 or survived:
                raise RuntimeError("Did not observe eviction of the test key")
        finally:
            cache.delete(victim)


def api_request(connection: HTTPConnection, method: str, path: str, payload=None):
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    body = json.dumps(payload) if payload is not None else None
    connection.request(method, path, body=body, headers=headers)
    response = connection.getresponse()
    data = response.read()
    return response.status, response.headers, json.loads(data) if data else None


def run_benchmark(product_id: int, samples: int) -> None:
    times = {"MISS": [], "HIT": []}
    path = f"/products/{product_id}"
    with closing(HTTPConnection("127.0.0.1", 8000, timeout=5)) as connection:
        status, _, _ = api_request(connection, "GET", path)
        if status != 200:
            raise RuntimeError(f"Could not prime product {product_id}: HTTP {status}")
        for _ in range(samples):
            status, _, _ = api_request(connection, "DELETE", f"{path}/cache")
            if status != 204:
                raise RuntimeError(f"Could not invalidate product {product_id}: HTTP {status}")
            for expected in times:
                start = time.perf_counter()
                status, headers, _ = api_request(connection, "GET", path)
                elapsed_ms = (time.perf_counter() - start) * 1000
                observed = headers.get("X-Cache")
                if status != 200 or observed != expected:
                    raise RuntimeError(f"Expected 200 {expected}, got {status} {observed}")
                times[expected].append(elapsed_ms)
    for label, cache_state in (("Cold", "MISS"), ("Warm", "HIT")):
        timings = times[cache_state]
        p95 = sorted(timings)[math.ceil(len(timings) * 0.95) - 1]
        print(
            f"{label} ({cache_state}): n={len(timings)}, "
            f"median={median(timings):.3f} ms, p95={p95:.3f} ms"
        )


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Local Cache Lab experiments")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="exercise commands and TTL")
    commands.add_parser("stats", help="show current Memcached counters")
    commands.add_parser("eviction", help="fill Memcached until a key is evicted")
    benchmark = commands.add_parser("benchmark", help="compare cold and warm GETs")
    benchmark.add_argument("--product-id", type=positive_int, default=1)
    benchmark.add_argument("--requests", type=positive_int, default=30, help="sample pairs")
    args = parser.parse_args()

    match args.command:
        case "demo":
            run_demo()
        case "stats":
            with closing(new_cache_client()) as cache:
                stats = cache.stats()
                for field in STATS_FIELDS:
                    print(f"{field:<16} {stats[field.encode()]}")
        case "eviction":
            run_eviction()
        case "benchmark":
            run_benchmark(args.product_id, args.requests)


if __name__ == "__main__":
    main()
