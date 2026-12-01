import contextlib
import json
import logging
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import requests
import sentry_sdk
from sentry_sdk.transport import Transport

import main
import monitoring
from event import DanceEvent


class MemoryTransport(Transport):
    def __init__(self):
        super().__init__()
        self.envelopes = []

    def capture_envelope(self, envelope):
        self.envelopes.append(envelope)


class MonitoringTests(unittest.TestCase):
    def test_downloader_failures_are_reported_without_stopping_the_crawl(self):
        transport = MemoryTransport()
        metrics = []
        real_init = sentry_sdk.init

        def init_with_memory_transport(**options):
            return real_init(
                **options,
                transport=transport,
                before_send_metric=lambda metric, hint: (
                    metrics.append(metric) or metric
                ),
            )

        request = requests.Request("GET", "https://example.com/events").prepare()
        response = requests.Response()
        response.status_code = 503
        failures = [
            ValueError("Invalid event date"),
            requests.HTTPError("Unavailable", request=request, response=response),
            requests.ConnectionError("Offline", request=request),
        ]
        old_level = main.logger.level
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                patch.dict(
                    os.environ,
                    {"SENTRY_DSN": "https://key@example.com/1"},
                    clear=True,
                )
            )
            stack.enter_context(
                patch.object(main.logger, "handlers", [logging.NullHandler()])
            )
            stack.enter_context(patch.object(main.logger, "propagate", False))
            stack.enter_context(
                patch.object(monitoring.sentry_sdk, "init", init_with_memory_transport)
            )
            monitoring.init_sentry()
            stack.callback(sentry_sdk.get_client().close)
            stack.callback(main.logger.setLevel, old_level)
            main.logger.setLevel(logging.INFO)
            downloaders = [
                name
                for name in vars(main)
                if name.startswith("download_") and name != "download_events"
            ]
            downloaded_events = [object(), object()]
            for index, name in enumerate(downloaders):
                mock = stack.enter_context(patch.object(main, name, return_value=[]))
                if index < len(failures):
                    mock.side_effect = failures[index]
                elif index == len(failures):
                    mock.return_value = downloaded_events

            with sentry_sdk.start_span(name="Test crawl"):
                events, metadata = main.download_events()
            sentry_sdk.flush()

        self.assertEqual(events, downloaded_events)
        self.assertEqual(metadata.count, 2)
        self.assertEqual(len(metadata.error_messages), 3)
        captured = [
            item.get_event()
            for envelope in transport.envelopes
            for item in envelope.items
            if item.headers["type"] == "event"
        ]
        self.assertCountEqual(
            [event["exception"]["values"][-1]["type"] for event in captured],
            ["ValueError", "HTTPError", "ConnectionError"],
        )
        self.assertTrue(all(event["extra"]["school"] for event in captured))
        item_types = {
            item.headers["type"]
            for envelope in transport.envelopes
            for item in envelope.items
        }
        self.assertIn("log", item_types)
        self.assertIn("span", item_types)
        crawl_metrics = [m for m in metrics if m["name"] == "dancetime.events.crawled"]
        self.assertEqual(len(crawl_metrics), len(downloaders) - len(failures))
        self.assertEqual(sum(m["value"] for m in crawl_metrics), metadata.count)
        self.assertTrue(all(m["type"] == "gauge" for m in crawl_metrics))
        self.assertTrue(all(m["attributes"]["school"] for m in crawl_metrics))

    def test_generated_count_matches_output_and_is_not_reported_on_write_failure(self):
        now = datetime.now()
        events = [
            DanceEvent(
                now + timedelta(days=days),
                "Dance",
                None,
                "",
                "School",
                "https://example.com",
            )
            for days in (-2, 2)
        ]
        metadata = main.MetaData(2, now, timedelta(seconds=1), [])
        with (
            tempfile.TemporaryDirectory() as output,
            patch("sys.argv", ["main.py", "--output", output]),
            patch.object(main, "download_events", return_value=(events, metadata)),
            patch.object(main.shutil, "copy"),
            patch.object(sentry_sdk.metrics, "gauge") as gauge,
        ):
            main.main()
            generated = json.loads((Path(output) / "events.json").read_text())
            self.assertEqual(generated["event_count"], 1)
            gauge.assert_called_once_with(
                "dancetime.events.generated", generated["event_count"]
            )

            gauge.reset_mock()
            with (
                patch.object(main, "write_html", side_effect=OSError("Disk full")),
                self.assertRaises(OSError),
            ):
                main.main()
            gauge.assert_not_called()

    def test_no_dsn_leaves_monitoring_disabled(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(sentry_sdk, "init") as init,
        ):
            monitoring.init_sentry()
            init.assert_not_called()
            self.assertIsInstance(monitoring.crawl_monitor(), contextlib.nullcontext)

    def test_cron_requires_explicit_production_opt_in(self):
        env = {"SENTRY_DSN": "https://key@example.com/1", "SENTRY_CRON_MONITOR": "1"}
        with patch.dict(os.environ, env, clear=True):
            self.assertIsInstance(monitoring.crawl_monitor(), contextlib.nullcontext)
            os.environ["SENTRY_ENVIRONMENT"] = "production"
            self.assertIsInstance(monitoring.crawl_monitor(), monitoring.monitor)
            del os.environ["SENTRY_CRON_MONITOR"]
            self.assertIsInstance(monitoring.crawl_monitor(), contextlib.nullcontext)


if __name__ == "__main__":
    unittest.main()
