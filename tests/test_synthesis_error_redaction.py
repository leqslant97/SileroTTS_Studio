"""API error diagnostics never echo the configured token or its URL encoding."""

import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_regressions as regression

studio = regression.studio


class SynthesisErrorRedactionTests(unittest.TestCase):
    TOKEN = "AUDIT-ONLY-Token+/= ёж"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        config = copy.deepcopy(studio.DEFAULT_CONFIG)
        config.update(input_dir=str(self.root / "input"), output_dir=str(self.root / "output"),
                      cache_dir=str(self.root / "cache"), use_cache=False,
                      normalizer_enabled=False, max_retries=3, api_time_window=0,
                      api_max_requests=100, api_token=self.TOKEN)
        self.processor = studio.TTSProcessor(config, shared_processing_statuses={})
        self.addCleanup(self.processor.cleanup_transient_audio_files)
        self.fallback = self.root / "fallback.ogg"
        self.processor._get_silence_file = mock.Mock(return_value=self.fallback)
        self.processor._wait_for_retry = mock.Mock(return_value=True)
        self.processor.error_callback = mock.Mock()

    def token_forms(self):
        encoded = studio.urllib.parse.quote(self.TOKEN, safe="")
        encoded_plus = studio.urllib.parse.quote_plus(self.TOKEN, safe="")
        lower_hex = studio.re.sub(r"%[0-9A-F]{2}", lambda match: match.group().lower(), encoded)
        return (self.TOKEN, encoded, encoded_plus, lower_hex)

    def assert_redacted(self, message):
        for token in self.token_forms():
            self.assertNotIn(token, message)
        self.assertIn("[REDACTED]", message)

    def response(self, status, message, *, detail=None):
        response = mock.Mock(status_code=status)
        response.json.return_value = {"detail": detail}
        response.raise_for_status.side_effect = studio.requests.exceptions.HTTPError(
            message, response=response
        )
        self.processor.session.post = mock.Mock(return_value=response)
        return response

    def test_redacts_plain_and_url_encoded_values_without_case_sensitive_hex_assumption(self):
        for value in self.token_forms():
            with self.subTest(value=value):
                self.assertEqual(studio._redact_api_token(f"before {value} after", self.TOKEN),
                                 "before [REDACTED] after")

    def test_empty_token_preserves_diagnostics(self):
        message = "503 Server Error for url: http://localhost/path?name=value"
        for token in ("", None):
            with self.subTest(token=token):
                self.assertEqual(studio._redact_api_token(message, token), message)

    def test_url_credentials_end_at_authority_and_scheme_case_is_preserved(self):
        for credentials in ("reader", "reader:", ":sample", "reader:sample"):
            with self.subTest(credentials=credentials):
                address = f"HTTPS://{credentials}@example.test/book?id=a@b"
                self.assertEqual(studio._redact_api_token(address, None),
                                 "HTTPS://[REDACTED]@example.test/book?id=a@b")
        address = "https://example.test?q=mail:a@b"
        self.assertEqual(studio._redact_api_token(address, None), address)

    def test_422_masks_previews_before_truncation_and_callback_diagnostics(self):
        self.response(422, "422 Client Error", detail="invalid input")
        text = "А" * 170 + " " + self.TOKEN
        callback = mock.Mock(side_effect=ValueError("UI " + self.TOKEN))
        with self.assertLogs(level="WARNING") as captured:
            result = self.processor.synthesize_sentence(text, self.token_forms()[1],
                                                        request_callback=callback)
        self.assertEqual(result, (self.fallback, False))
        message = "\n".join(captured.output)
        self.assert_redacted(message)
        self.assertNotIn("AUDIT", message)
        self.assertEqual(self.processor.session.post.call_count, 1)

    def test_http_error_retains_url_payload_retry_count_and_failure_result(self):
        self.processor.cfg["api_url"] = "http://localhost/path?api_token=" + self.token_forms()[1]
        self.response(503, "503 Server Error for url: " + self.processor.cfg["api_url"]
                      + " plain=" + self.TOKEN)
        with self.assertLogs(level="WARNING") as captured:
            result = self.processor.synthesize_sentence("Фраза.", "Фраза.")
        self.assertEqual(result, (self.fallback, False))
        self.assertEqual(self.processor.session.post.call_count, 3)
        self.assertEqual(self.processor._wait_for_retry.call_count, 2)
        self.assertFalse(self.processor.is_stopped)
        self.processor.error_callback.assert_not_called()
        self.assert_redacted("\n".join(captured.output))
        for call in self.processor.session.post.call_args_list:
            self.assertEqual(call.args, (self.processor.cfg["api_url"],))
            self.assertEqual(call.kwargs["json"]["api_token"], self.TOKEN)
            self.assertEqual(call.kwargs["timeout"], 30)

    def test_network_error_retains_retry_count_and_does_not_log_secret(self):
        self.processor.session.post = mock.Mock(side_effect=studio.requests.exceptions.ConnectionError(
            "local connection failed: " + " ".join(self.token_forms())
        ))
        with self.assertLogs(level="ERROR") as captured:
            result = self.processor.synthesize_sentence("Фраза.", "Фраза.")
        self.assertEqual(result, (self.fallback, False))
        self.assertEqual(self.processor.session.post.call_count, 3)
        self.assertEqual(self.processor._wait_for_retry.call_count, 2)
        self.assertFalse(self.processor.is_stopped)
        self.assert_redacted("\n".join(captured.output))

    def test_422_validation_detail_stays_nonretryable_and_redacts_all_token_forms(self):
        self.response(422, "422 Client Error", detail={"message": "Invalid input",
                                                     "input": list(self.token_forms())})
        with self.assertLogs(level="WARNING") as captured:
            result = self.processor.synthesize_sentence("Фраза.", "Фраза.")
        self.assertEqual(result, (self.fallback, False))
        self.assertEqual(self.processor.session.post.call_count, 1)
        self.processor._wait_for_retry.assert_not_called()
        self.assertFalse(self.processor.is_stopped)
        self.assert_redacted("\n".join(captured.output))

    def test_invalid_token_422_still_stops_and_reports_critical_error(self):
        self.response(422, "422 Client Error", detail="unknown api token: " + self.TOKEN)
        with self.assertLogs(level="ERROR") as captured:
            result = self.processor.synthesize_sentence("Фраза.", "Фраза.")
        self.assertEqual(result, (None, False))
        self.assertTrue(self.processor.is_stopped)
        self.assertEqual(self.processor.session.post.call_count, 1)
        self.processor._wait_for_retry.assert_not_called()
        self.processor._get_silence_file.assert_not_called()
        self.processor.error_callback.assert_called_once()
        self.assertIn("Неверный API Token", self.processor.error_callback.call_args.args[0])
        self.assertNotIn(self.TOKEN, "\n".join(captured.output))


if __name__ == "__main__":
    unittest.main()
