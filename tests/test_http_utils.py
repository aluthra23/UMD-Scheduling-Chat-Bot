import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import requests

from helping_files import http_utils


def response(status):
    result = requests.Response()
    result.status_code = status
    return result


class FetchTests(unittest.TestCase):
    def fetch(self, side_effect, **kwargs):
        sleeps = []
        with mock.patch("requests.get", side_effect=side_effect) as get:
            try:
                result = http_utils.fetch("https://example.test", sleep=sleeps.append, **kwargs)
            except Exception as error:
                result = error
        return result, get.call_count, sleeps

    def test_retries_server_errors_then_succeeds(self):
        result, calls, sleeps = self.fetch([response(503), response(500), response(200)])
        self.assertEqual(result.status_code, 200)
        self.assertEqual(calls, 3)
        self.assertEqual(sleeps, [5, 10])

    def test_retries_timeouts_and_connection_errors(self):
        result, calls, _ = self.fetch([requests.Timeout(), requests.ConnectionError(), response(200)])
        self.assertEqual(result.status_code, 200)
        self.assertEqual(calls, 3)

    def test_raises_after_exhausting_retries(self):
        result, calls, _ = self.fetch([response(503)] * 4)
        self.assertIsInstance(result, requests.HTTPError)
        self.assertEqual(calls, 4)

    def test_raises_last_network_error(self):
        result, calls, _ = self.fetch([requests.Timeout()] * 4)
        self.assertIsInstance(result, requests.Timeout)
        self.assertEqual(calls, 4)

    def test_non_retryable_error_raises_immediately(self):
        result, calls, sleeps = self.fetch([response(403), response(200)])
        self.assertIsInstance(result, requests.HTTPError)
        self.assertEqual(calls, 1)
        self.assertEqual(sleeps, [])

    def test_not_found_raises_by_default(self):
        result, calls, _ = self.fetch([response(404)])
        self.assertIsInstance(result, requests.HTTPError)
        self.assertEqual(calls, 1)

    def test_not_found_returns_none_when_allowed(self):
        result, calls, _ = self.fetch([response(404)], allow_not_found=True)
        self.assertIsNone(result)
        self.assertEqual(calls, 1)


class CutOffResponseTests(unittest.TestCase):
    """Testudo sometimes drops the connection partway through a page, so use a real server that does too."""

    PAGE = b"<html>full page</html>"

    def fetch_with_cut_offs(self, cut_offs):
        """Fetch a page whose first `cut_offs` responses end early; return (result or error, request count)."""
        requests_seen = []

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                requests_seen.append(self.path)
                self.send_response(200)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.wfile.write(b"%x\r\n%s\r\n" % (len(CutOffResponseTests.PAGE), CutOffResponseTests.PAGE))
                if len(requests_seen) > cut_offs:
                    self.wfile.write(b"0\r\n\r\n")  # The final chunk, without which the page is incomplete.
                self.close_connection = True

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        try:
            result = http_utils.fetch(f"http://127.0.0.1:{server.server_port}/", sleep=lambda seconds: None)
        except requests.RequestException as error:
            result = error
        finally:
            server.shutdown()
            server.server_close()
        return result, len(requests_seen)

    def test_retries_a_page_that_is_cut_off(self):
        result, count = self.fetch_with_cut_offs(1)
        self.assertEqual(getattr(result, "content", result), self.PAGE)
        self.assertEqual(count, 2)

    def test_raises_rather_than_returning_a_partial_page(self):
        result, count = self.fetch_with_cut_offs(99)
        self.assertIsInstance(result, requests.exceptions.ChunkedEncodingError)
        self.assertEqual(count, 4)


if __name__ == "__main__":
    unittest.main()
