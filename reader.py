import argparse
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import NamedTuple, Optional

MINUTES_PER_DAY = 24 * 60


class Departure(NamedTuple):
    at: datetime
    route: str
    destination: str


class Town(NamedTuple):
    id: str
    name: str
    municipality: str
    zone: str


def date_key(day: date) -> int:
    return day.year * 10000 + day.month * 100 + day.day


def runs_on(service: list, day: date) -> bool:
    weekdays, start, end, added, removed = service
    key = date_key(day)
    if key in removed:
        return False
    if key in added:
        return True
    return weekdays[day.weekday()] == "1" and start <= key <= end


def next_departures(data: dict, stop_id: str, now: datetime, limit: int = 5) -> list[Departure]:
    stop = next(index for index, row in enumerate(data["stops"]) if row[0] == stop_id)
    minute_now = now.hour * 60 + now.minute
    midnight = datetime.combine(now.date(), time())
    departures = []
    for day_offset in (-1, 0, 1):
        service_day = now.date() + timedelta(days=day_offset)
        active = {index for index, service in enumerate(data["services"]) if runs_on(service, service_day)}
        for pattern_index, service, start in data["trips"]:
            if service not in active:
                continue
            route, _, _, stops, offsets, arrival_only = data["patterns"][pattern_index]
            for position, stop_index in enumerate(stops):
                minute = day_offset * MINUTES_PER_DAY + start + offsets[position]
                if stop_index == stop and position not in arrival_only and minute >= minute_now:
                    departures.append(
                        Departure(
                            midnight + timedelta(minutes=minute),
                            data["routes"][route][1],
                            data["stops"][stops[-1]][1],
                        )
                    )
    return sorted(departures)[:limit]


def stop_town(data: dict, stop_id: str) -> Optional[Town]:
    row = next(row for row in data["stops"] if row[0] == stop_id)
    town_index = row[4] if len(row) > 4 else None
    return None if town_index is None else Town(*data["towns"][town_index])


def decode_polyline(encoded: str) -> list[tuple[float, float]]:
    values, value, shift = [], 0, 0
    for character in encoded:
        chunk = ord(character) - 63
        value |= (chunk & 0x1F) << shift
        shift += 5
        if chunk < 0x20:
            values.append(~(value >> 1) if value & 1 else value >> 1)
            value, shift = 0, 0
    points, lat, lon = [], 0, 0
    for delta_lat, delta_lon in zip(values[::2], values[1::2]):
        lat, lon = lat + delta_lat, lon + delta_lon
        points.append((lat / 1e5, lon / 1e5))
    return points


def main() -> None:
    parser = argparse.ArgumentParser(description="Print the next departures at a stop from a bus-data city JSON.")
    parser.add_argument("city_json", type=Path)
    parser.add_argument("stop_id")
    parser.add_argument("now", type=datetime.fromisoformat, help="local date and time, for example 2026-11-27T08:00")
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()
    data = json.loads(args.city_json.read_bytes())
    town = stop_town(data, args.stop_id)
    if town:
        print(f"{town.name}, {town.municipality}")
    for departure in next_departures(data, args.stop_id, args.now, args.limit):
        print(f"{departure.at:%Y-%m-%d %H:%M}  {departure.route:<8}  {departure.destination}")


if __name__ == "__main__":
    main()
