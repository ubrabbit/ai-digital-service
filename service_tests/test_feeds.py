import os
import unittest
from unittest.mock import patch

import httpx

from ai_digital_service.markets import QUOTE_URL, quotes
from ai_digital_service.sources import FeedClient
from digital_oracle.providers.fred import FredProvider
from digital_oracle.providers.polymarket import PolymarketProvider


class FeedTests(unittest.TestCase):
    @patch.dict(os.environ, DIGITAL_FEED_PROXY="socks5h://proxy.test:1080")
    @patch("httpx.get")
    def test_fixed_providers_share_only_the_configured_egress(self, get):
        request = httpx.Request("GET", "https://example.test")
        get.side_effect = [
            httpx.Response(
                200, request=request, text="observation_date,DGS10\n2026-12-10,4.93"
            ),
            httpx.Response(200, request=request, json=[]),
        ]
        feed = FeedClient()
        series = FredProvider(feed).get_series("DGS10")
        self.assertEqual(series.observations[0].value, 4.93)
        self.assertIsNone(PolymarketProvider(feed).get_event("gold"))
        self.assertEqual(get.call_count, 2)
        for call in get.call_args_list:
            self.assertEqual(call.kwargs["proxy"], "socks5h://proxy.test:1080")
            self.assertFalse(call.kwargs["trust_env"])
            self.assertLessEqual(call.kwargs["timeout"], 25)

    @patch("httpx.get")
    def test_reject_provider_error_without_retrying_directly(self, get):
        request = httpx.Request("GET", "https://example.test")
        get.return_value = httpx.Response(503, request=request, json=[])
        with self.assertRaises(httpx.HTTPStatusError):
            PolymarketProvider(FeedClient()).get_event("gold")
        get.assert_called_once()

    @patch.dict(os.environ, DIGITAL_FEED_PROXY="socks5h://proxy.test:1080")
    @patch("httpx.get")
    def test_intraday_batch_uses_egress_and_preserves_the_sina_referer(self, get):
        get.return_value = httpx.Response(
            200,
            request=httpx.Request("GET", QUOTE_URL),
            text='var hq_str_hf_GC="3754.467,,3753,3754,3763,3662,05:59:55,3745,3704,0,2,2,2026-12-12,name";',
        )
        with patch("digital_oracle.http.UrllibJsonClient.get_text", return_value=""):
            result = quotes()
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args.args, (QUOTE_URL,))
        self.assertEqual(get.call_args.kwargs["proxy"], "socks5h://proxy.test:1080")
        self.assertEqual(
            get.call_args.kwargs["headers"]["Referer"], "https://finance.sina.com.cn/"
        )
        self.assertEqual(result["GC"]["date"], "2026-12-11")
