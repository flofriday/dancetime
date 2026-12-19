import concurrent.futures
import re
from datetime import datetime, timedelta

import dateparser
import requests
from bs4 import BeautifulSoup

from event import DanceEvent
from holiday import holidays
from timeutil import Weekday, weekly_event


# Website is sorta static so it might be fine to just add the tanzcafe this way: FIXME
def create_tanzcaffee() -> list[DanceEvent]:
    events = []
    holiday_dates = holidays()
    # Every day except saturday
    for weekday in [
        Weekday.MON,
        Weekday.TUE,
        Weekday.WED,
        Weekday.THU,
        Weekday.FRI,
        Weekday.SUN,
    ]:
        weekly_events = weekly_event(
            weekday,
            DanceEvent(
                starts_at=dateparser.parse("17:00"),
                ends_at=dateparser.parse("18:00"),
                name="Tanzcafe",
                price_euro_cent=500,
                description="""Wehlistraße 150, 1020 Wien\n
                                5-Uhr-Tee in Wien\n
                                Standard, Latein, Boogie Woogie\n
                                klimatisierte Räumlichkeiten\n
                                genieße bei Schönwetter unsere Terrasse\n
                                ausgenommen an Feiertagen\n
                            """,
                dancing_school="Chris",
                website="https://www.tanzschulechris.at/perfektionen/tanzcafe_wien",
            ),
        )
        events += [
            event
            for event in weekly_events
            if event.starts_at.date() not in holiday_dates
        ]

    return events


# Parses any string that contains either time in the format
# `15` or `15:34`.
def parse_time(text: str) -> tuple[int, int]:
    match = re.search(r"(\d{2}):?(\d{2})?", text)
    if match:
        hour, minute = match.groups()
        return int(hour), int(minute or 0)
    else:
        raise ValueError(f"Invalid time format: {text}")


def download_chris_event(url: str) -> DanceEvent | None:
    try:
        response = requests.get(url, timeout=10)
        response.raise_for_status()
    except requests.RequestException:
        # The overview sometimes links to events that don't exist. Skip any
        # event we can't download so we can still show the others.
        return None

    soup = BeautifulSoup(response.text, features="html.parser")

    base_date = datetime.strptime(
        soup.find(class_="news-list-date").text.strip(), "%d.%m.%Y"
    )

    try:
        start_hour, start_minute = parse_time(soup.find(class_="event-starttime").text)
        starts_at = base_date.replace(hour=int(start_hour), minute=int(start_minute))
    except Exception:
        # We cannot handle events that don't specify at least a starting time
        return None

    try:
        end_hour, end_minute = parse_time(soup.find(class_="event-endtime").text)
        if end_hour == 24 and end_minute == 0:
            # The site uses 24:00 for midnight at the end of the event's date.
            ends_at = base_date + timedelta(days=1)
        else:
            ends_at = base_date.replace(hour=end_hour, minute=end_minute)
        if ends_at < starts_at:
            ends_at += timedelta(days=1)
    except AttributeError:
        ends_at = None

    name = soup.select_one(".header > h2:nth-child(1)").text.strip()
    # FIXME: hardcoded €7/person on Perfektion detail pages (e.g. …/perfektion-1)
    price = 700 if name == "Perfektion" else None

    return DanceEvent(
        starts_at=starts_at,
        ends_at=ends_at,
        name=name,
        price_euro_cent=price,
        description=soup.find(class_="news-text-wrap").text.strip(),
        dancing_school="Chris",
        website=url,
    )


# We need to download and parse HTML for chris events. Unfortunately the
# event overview doesn't have all the events information. So we first
# need to gather the links for each individual event and then download them
# separately.
def download_chris_events() -> list[DanceEvent | None]:
    response = requests.get(
        "https://www.tanzschulechris.at/perfektionen/tanzcafe_wien_1", timeout=10
    )
    response.raise_for_status()

    soup = BeautifulSoup(response.text, features="html.parser")
    event_items = soup.find_all(class_="news-list-item")

    event_links = [
        "https://www.tanzschulechris.at" + e.find("a")["href"] for e in event_items
    ]

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=max(1, len(event_links))
    ) as executor:
        events = list(executor.map(download_chris_event, event_links))

    return events


def download_chris() -> list[DanceEvent]:
    downloaded_events = [e for e in download_chris_events() if e is not None]
    tanzcaffee_events = create_tanzcaffee()
    return downloaded_events + tanzcaffee_events
