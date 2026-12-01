import logging
import os
from contextlib import nullcontext

import sentry_sdk
from sentry_sdk.crons import monitor
from sentry_sdk.integrations.logging import LoggingIntegration


def init_sentry():
    # Keep local builds usable without a Sentry account or network access.
    if not os.environ.get("SENTRY_DSN"):
        return

    environment = os.environ.get("SENTRY_ENVIRONMENT", "development")
    sentry_sdk.init(
        dsn=os.environ["SENTRY_DSN"],
        environment=environment,
        traces_sample_rate=0.1 if environment == "production" else 1.0,
        integrations=[LoggingIntegration(event_level=logging.ERROR)],
        # Requests only go to third-party dance school sites.
        trace_propagation_targets=[],
    )


def crawl_monitor():
    # Opt in at deployment: the first check-in creates the monitor in Sentry.
    if (
        os.environ.get("SENTRY_DSN")
        and os.environ.get("SENTRY_ENVIRONMENT") == "production"
        and os.environ.get("SENTRY_CRON_MONITOR") == "1"
    ):
        return monitor(
            monitor_slug="dancetime-hourly-crawl",
            monitor_config={
                "schedule": {"type": "crontab", "value": "0 * * * *"},
                "timezone": "Europe/Vienna",
                "checkin_margin": 10,
                "max_runtime": 30,
                "failure_issue_threshold": 1,
                "recovery_threshold": 1,
            },
        )
    return nullcontext()
