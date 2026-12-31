import time
import unittest
from http.client import HTTPConnection

from lab import api_request, new_cache_client


class CacheLabTests(unittest.TestCase):
    def setUp(self):
        self.api = HTTPConnection("127.0.0.1", 8000, timeout=5)
        self.addCleanup(self.api.close)
        self.cache = new_cache_client()
        self.addCleanup(self.cache.close)

    def get_product(self, product_id, expected_cache):
        status, headers, body = api_request(self.api, "GET", f"/products/{product_id}")
        self.assertEqual(status, 200, body)
        self.assertEqual(headers["X-Cache"], expected_cache)
        return body

    def clear_cache(self, product_id):
        status, _, body = api_request(self.api, "DELETE", f"/products/{product_id}/cache")
        self.assertEqual(status, 204, body)

    def update_price(self, product_id, price):
        status, _, body = api_request(
            self.api, "PATCH", f"/products/{product_id}", {"price_cents": price}
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["price_cents"], price)

    def test_cache_aside_and_manual_invalidation(self):
        self.clear_cache(1)
        status, _, before = api_request(self.api, "GET", "/cache/stats")
        self.assertEqual(status, 200, before)

        cold = self.get_product(1, "MISS")
        self.assertEqual(cold, self.get_product(1, "HIT"))
        status, _, after = api_request(self.api, "GET", "/cache/stats")
        self.assertEqual(status, 200, after)
        self.assertGreater(after["get_hits"], before["get_hits"])
        self.assertGreater(after["get_misses"], before["get_misses"])

        self.clear_cache(1)
        self.clear_cache(1)  # deleting an absent cache entry is idempotent
        self.assertEqual(cold, self.get_product(1, "MISS"))

    def test_expired_item_refills(self):
        self.clear_cache(2)
        product = self.get_product(2, "MISS")
        # Shorten this specific key's TTL so the check runs quickly at any lab TTL.
        self.assertTrue(self.cache.touch("product:2", expire=2))
        deadline = time.monotonic() + 5
        while self.cache.get("product:2") is not None:
            self.assertLess(time.monotonic(), deadline, "Cache item did not expire")
            time.sleep(0.1)
        self.assertEqual(product, self.get_product(2, "MISS"))
        self.assertEqual(product, self.get_product(2, "HIT"))

    def test_write_invalidates_cached_price(self):
        self.clear_cache(3)
        price = self.get_product(3, "MISS")["price_cents"]
        self.get_product(3, "HIT")
        self.addCleanup(self.update_price, 3, price)

        new_price = price + 1 if price < 2_147_483_647 else price - 1
        self.update_price(3, new_price)
        self.assertIsNone(self.cache.get("product:3"))
        fresh = self.get_product(3, "MISS")
        self.assertEqual(fresh["price_cents"], new_price)
        self.assertEqual(fresh, self.get_product(3, "HIT"))

    def test_missing_products_and_invalid_price(self):
        for _ in range(2):
            status, headers, _ = api_request(self.api, "GET", "/products/99999")
            self.assertEqual((status, headers["X-Cache"]), (404, "MISS"))
        status, _, _ = api_request(self.api, "PATCH", "/products/99999", {"price_cents": 10})
        self.assertEqual(status, 404)
        status, _, _ = api_request(self.api, "PATCH", "/products/1", {"price_cents": -1})
        self.assertEqual(status, 422)


if __name__ == "__main__":
    unittest.main(verbosity=2)
