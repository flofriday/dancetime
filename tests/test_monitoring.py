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
            patch.object(main, "init_sentry"),
            patch.object(main, "crawl_monitor", return_value=contextlib.nullcontext()),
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

    def test_verbose_reports_missing_settings_when_monitoring_is_disabled(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(sentry_sdk, "init") as init,
            self.assertLogs(monitoring.logger, level=logging.INFO) as logs,
        ):
            monitoring.init_sentry(verbose=True)
        init.assert_not_called()
        for name in (
            "SENTRY_DSN",
            "SENTRY_ENVIRONMENT",
            "SENTRY_CRON_MONITOR",
            "SENTRY_DEBUG",
        ):
            self.assertIn(f"{name}=<unset>", "\n".join(logs.output))
        self.assertIn("Sentry monitoring disabled", logs.output[-1])

    def test_verbose_prints_settings_and_overrides_debug_environment(self):
        env = {
            "SENTRY_DSN": "https://key@example.com/1",
            "SENTRY_ENVIRONMENT": "production",
            "SENTRY_CRON_MONITOR": "1",
            "SENTRY_DEBUG": "false",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(sentry_sdk, "init") as init,
            self.assertLogs(monitoring.logger, level=logging.INFO) as logs,
        ):
            monitoring.init_sentry(verbose=True)
        for name, value in env.items():
            self.assertIn(f"{name}={value}", "\n".join(logs.output))
        self.assertTrue(init.call_args.kwargs["debug"])
        self.assertIn("Sentry monitoring initialized", logs.output[-1])

    def test_verbose_cli_initializes_monitoring_before_crawling(self):
        for flag in ("--verbose", "-v"):
            with self.subTest(flag=flag):
                calls = []
                with (
                    patch("sys.argv", ["main.py", flag, "--output", "dist"]),
                    patch.object(
                        main,
                        "init_sentry",
                        side_effect=lambda verbose, calls=calls: calls.append(
                            ("init", verbose)
                        ),
                    ),
                    patch.object(
                        main, "crawl_monitor", return_value=contextlib.nullcontext()
                    ),
                    patch.object(
                        sentry_sdk, "start_span", return_value=contextlib.nullcontext()
                    ),
                    patch.object(
                        main,
                        "generate_outputs",
                        side_effect=lambda output, calls=calls: calls.append(
                            ("generate", output)
                        ),
                    ),
                ):
                    main.main()
                self.assertEqual(calls, [("init", True), ("generate", "dist")])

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
