import logging
import os
from contextlib import nullcontext

import sentry_sdk
from sentry_sdk.crons import monitor
from sentry_sdk.integrations.logging import LoggingIntegration

logger = logging.getLogger(__name__)


def init_sentry(verbose=False):
    if verbose:
        for name in (
            "SENTRY_DSN",
            "SENTRY_ENVIRONMENT",
            "SENTRY_CRON_MONITOR",
            "SENTRY_DEBUG",
        ):
            logger.info("%s=%s", name, os.environ.get(name, "<unset>"))

    # Keep local builds usable without a Sentry account or network access.
    if not os.environ.get("SENTRY_DSN"):
        if verbose:
            logger.info("Sentry monitoring disabled: SENTRY_DSN is not set.")
        return

    environment = os.environ.get("SENTRY_ENVIRONMENT", "development")
    sentry_sdk.init(
        dsn=os.environ["SENTRY_DSN"],
        environment=environment,
        debug=True if verbose else None,
        traces_sample_rate=0.1 if environment == "production" else 1.0,
        integrations=[LoggingIntegration(event_level=logging.ERROR)],
        # Requests only go to third-party dance school sites.
        trace_propagation_targets=[],
    )
    if verbose:
        logger.info(
            "Sentry monitoring initialized: environment=%s, SDK debug logging enabled.",
            environment,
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
