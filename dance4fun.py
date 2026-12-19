import concurrent.futures
from contextlib import suppress
from datetime import datetime

import requests

from event import DanceEvent


def parse_datetimes(date: str, time: str) -> datetime:
    return datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M")


def download_dance4fun_page(page: int) -> list[DanceEvent]:
    url = f"https://retro.danceforfun.at/termine.php?page={page}"
    response = requests.get(url, timeout=10)
    response.raise_for_status()
    data = response.json()

    events = []
    if not data.get("data"):
        return events

    for event in data.get("data", []):
        if event.get("kurstypname") != "Perfektion":
            continue

        if "tag" not in data:
            continue

        starts_at = parse_datetimes(data["tag"], event["von"])
        ends_at = parse_datetimes(data["tag"], event["bis"])
        events.append(
            DanceEvent(
                starts_at=starts_at,
                ends_at=ends_at,
                name=f"{event['kursname']}",
                price_euro_cent=350,  # static price since it is not provided in the API FIXME
                description=event.get("inhalte", ""),
                dancing_school="Dance4Fun",
                website="https://danceforfun.at/termine/",
            )
        )

    return events


def download_dance4fun() -> list[DanceEvent]:
    # Dance4Fun returns one day per page. Fetch all 100 days concurrently.
    days = 100
    with concurrent.futures.ThreadPoolExecutor(max_workers=days) as executor:
        futures = [
            executor.submit(download_dance4fun_page, page) for page in range(days)
        ]
        all_events = []

        for future in concurrent.futures.as_completed(futures):
            with suppress(Exception):
                all_events.extend(future.result())

    return all_events
