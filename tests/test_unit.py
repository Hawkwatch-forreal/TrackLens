import unittest

from tracklens.audit import origin_for
from tracklens.tracking import classify_request, cookie_metadata


class TrackingTests(unittest.TestCase):
    def test_distinguishes_loader_and_measurement(self):
        examples = (
            ("https://www.googletagmanager.com/gtm.js?id=GTM-SECRET", "Google Tag Manager", "loader"),
            ("https://region1.google-analytics.com/g/collect?cid=SECRET", "Google Analytics", "measurement"),
            ("https://googleads.g.doubleclick.net/pagead/viewthroughconversion/123?random=456",
             "Google Ads", "measurement"),
            ("https://www.facebook.com/tr/?id=123", "Meta Pixel", "measurement"),
            ("https://bat.bing.com/action/0?ti=123", "Microsoft UET", "measurement"),
        )
        for url, vendor, signal in examples:
            with self.subTest(vendor=vendor, signal=signal):
                result = classify_request(url, "fetch")
                self.assertIsNotNone(result)
                self.assertEqual((result.vendor, result.signal), (vendor, signal))
                self.assertNotIn("SECRET", repr(result))

    def test_checks_domain_and_path(self):
        for url in (
            "https://google-analytics.com.example/g/collect",
            "https://fakegoogle-analytics.com/g/collect",
            "https://google-analytics.com/unrelated/g/collect",
            "https://www.facebook.com/privacy/",
            "data:text/html,test",
        ):
            with self.subTest(url=url):
                self.assertIsNone(classify_request(url, "fetch"))

    def test_cookie_metadata_normalizes_names_and_discards_values(self):
        raw_cookie = {
            "name": "_ga_MEASUREMENT123", "value": "SECRET", "domain": ".example.test",
            "path": "/SECRET", "expires": 123.0, "httpOnly": True, "secure": True,
            "sameSite": "Lax", "partitionKey": "https://secret.test",
        }
        normalized = cookie_metadata(raw_cookie)
        self.assertEqual(normalized.name, "_ga_*")
        self.assertTrue(normalized.partitioned)
        self.assertTrue(normalized.persistent)
        self.assertNotIn("SECRET", repr(normalized))
        self.assertNotIn("secret.test", repr(normalized))
        self.assertEqual(cookie_metadata({**raw_cookie, "name": "visitor_SECRET"}).name, "(unclassified)")


class UrlTests(unittest.TestCase):
    def test_origin_drops_private_url_components(self):
        self.assertEqual(origin_for("https://example.fr:443/orders/123?q=private#item"), "https://example.fr")
        self.assertEqual(origin_for("http://[::1]:8000/test"), "http://[::1]:8000")
        self.assertEqual(origin_for("https://café.fr/"), "https://xn--caf-dma.fr")

    def test_requires_an_absolute_web_url_without_credentials(self):
        for url in ("file:///page", "example.fr", "https://user:pass@example.fr", "https://abc:wrong"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                origin_for(url)
