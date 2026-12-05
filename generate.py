import argparse
import csv
import gzip
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Iterator, NamedTuple, Optional

CITY_AGENCIES = {
    "cadiz": "CMTBC",
    "seville": "CTMAS",
    "granada": "CTAG",
    "malaga": "CTMAM",
    "gibraltar": "CTMCG",
    "almeria": "CTAL",
    "jaen": "CTJA",
    "cordoba": "CTMAC",
    "huelva": "CTHU",
}

CITY_CONSORTIA = {
    "cadiz": 2,
    "seville": 1,
    "granada": 3,
    "malaga": 4,
    "gibraltar": 5,
    "almeria": 6,
    "jaen": 7,
    "cordoba": 8,
    "huelva": 9,
}

CTAN_API = "https://api.ctan.es/v1/Consorcios"
TOWN_REQUEST_ATTEMPTS = 3
TOWN_REQUEST_TIMEOUT_SECONDS = 15
TOWN_REQUEST_WORKERS = 8
TOWN_DETAIL_BUDGET_SECONDS = 45
NO_DATA_STATUSES = (400, 404)
PLACEHOLDER_ZONE = "--"
NEARBY_TOWN_METERS = 300

HOLIDAY_CITIES = frozenset({"granada", "gibraltar", "almeria", "huelva", "cordoba"})
HOLIDAYS_FILE = Path(__file__).with_name("holidays.json")
HOLIDAYS_WARNING_DAYS = 60
SUNDAY = 6

SCHEMA_VERSION = 1
COORDINATE_DECIMALS = 5
SHAPE_TOLERANCE_METERS = 5
METERS_PER_DEGREE_LAT = 111_320
METERS_PER_DEGREE_LON_IN_ANDALUSIA = 88_900
WEEKDAY_COLUMNS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
NO_PICKUP = "1"
EXCEPTION_ADDED = "1"
EXCEPTION_REMOVED = "2"

STOP_LINE = re.compile(r'([^,"]+),"(.*)",(-?[0-9.]*),(-?[0-9.]*)')
GTFS_TIME = re.compile(r"(\d+):([0-5]\d):([0-5]\d)")
GTFS_DATE = re.compile(r"\d{8}")
HEX_COLOR = re.compile(r"[0-9A-Fa-f]{6}")


class FeedError(Exception):
    pass


class Stop(NamedTuple):
    id: str
    name: str
    lat: Optional[float]
    lon: Optional[float]


class Town(NamedTuple):
    id: str
    name: str
    municipality: str
    zone: str


class StopTown(NamedTuple):
    town: Optional[Town]
    source: str


FetchJson = Callable[[str], Any]
TownResolver = Callable[[str, list[Stop]], dict[str, StopTown]]

LISTED, STOP_DETAIL, NEARBY, UNKNOWN = "listed", "stop", "nearby", "none"
TOWN_SOURCES = (LISTED, STOP_DETAIL, NEARBY, UNKNOWN)


class Route(NamedTuple):
    id: str
    agency_id: str
    short_name: str
    long_name: str
    color: Optional[str]
    text_color: Optional[str]


class Trip(NamedTuple):
    id: str
    route_id: str
    service_id: str
    direction: Optional[int]
    shape_id: str


class StopTime(NamedTuple):
    stop_id: str
    minute: int
    can_board: bool


class Calendar(NamedTuple):
    weekdays: str
    start: int
    end: int


class Feed(NamedTuple):
    timezones: dict[str, str]
    routes: list[Route]
    trips: list[Trip]
    stop_times: dict[str, list[StopTime]]
    stops: dict[str, Stop]
    calendars: dict[str, Calendar]
    exceptions: dict[str, dict[int, str]]
    shapes: dict[str, list[tuple[float, float]]]


def read_table(archive: zipfile.ZipFile, name: str) -> Iterator[dict[str, str]]:
    with archive.open(f"{name}.txt") as raw:
        reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
        header = [column.strip() for column in next(reader)]
        for line_number, row in enumerate(reader, start=2):
            if not row:
                continue
            if len(row) != len(header):
                raise FeedError(f"{name}.txt line {line_number} has {len(row)} fields, expected {len(header)}")
            yield dict(zip(header, (value.strip() for value in row)))


def read_stops(archive: zipfile.ZipFile) -> dict[str, Stop]:
    lines = archive.read("stops.txt").decode("utf-8-sig").splitlines()
    if [column.strip() for column in lines[0].split(",")] != ["stop_id", "stop_name", "stop_lat", "stop_lon"]:
        raise FeedError(f"stops.txt header changed: {lines[0]}")
    stops = {}
    for line_number, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        match = STOP_LINE.fullmatch(line.strip())
        if not match:
            raise FeedError(f'stops.txt line {line_number} does not match id,"name",lat,lon: {line}')
        stop_id, name, lat, lon = match.groups()
        stops[stop_id] = Stop(stop_id, name.strip(), parse_coordinate(lat), parse_coordinate(lon))
    return stops


def read_shapes(archive: zipfile.ZipFile) -> dict[str, list[tuple[float, float]]]:
    points = defaultdict(list)
    for row in read_table(archive, "shapes"):
        points[row["shape_id"]].append((int(row["shape_pt_sequence"]), float(row["shape_pt_lat"]), float(row["shape_pt_lon"])))
    return {shape_id: [(lat, lon) for _, lat, lon in sorted(rows)] for shape_id, rows in points.items()}


def read_feed(zip_path: Path) -> Feed:
    with zipfile.ZipFile(zip_path) as archive:
        timezones = {row["agency_id"]: row["agency_timezone"] for row in read_table(archive, "agency")}
        routes = [
            Route(
                row["route_id"],
                row["agency_id"],
                row.get("route_short_name", ""),
                row.get("route_long_name", ""),
                parse_color(row.get("route_color", "")),
                parse_color(row.get("route_text_color", "")),
            )
            for row in read_table(archive, "routes")
        ]
        trips = [
            Trip(
                row["trip_id"],
                row["route_id"],
                row["service_id"],
                int(row["direction_id"]) if row.get("direction_id") else None,
                row.get("shape_id", ""),
            )
            for row in read_table(archive, "trips")
        ]
        stop_times_rows = defaultdict(list)
        for row in read_table(archive, "stop_times"):
            stop_times_rows[row["trip_id"]].append(
                (
                    int(row["stop_sequence"]),
                    StopTime(
                        row["stop_id"],
                        parse_minute(row["departure_time"] or row["arrival_time"]),
                        row.get("pickup_type", "") != NO_PICKUP,
                    ),
                )
            )
        stop_times = {trip_id: [stop_time for _, stop_time in sorted(rows)] for trip_id, rows in stop_times_rows.items()}
        calendars = {
            row["service_id"]: Calendar(
                parse_weekdays(row),
                parse_date(row["start_date"]),
                parse_date(row["end_date"]),
            )
            for row in read_table(archive, "calendar")
        }
        exceptions = defaultdict(dict)
        for row in read_table(archive, "calendar_dates"):
            if row["exception_type"] not in (EXCEPTION_ADDED, EXCEPTION_REMOVED):
                raise FeedError(f"calendar_dates.txt has unknown exception_type {row['exception_type']}")
            exceptions[row["service_id"]][parse_date(row["date"])] = row["exception_type"]
        return Feed(
            timezones,
            routes,
            trips,
            stop_times,
            read_stops(archive),
            calendars,
            dict(exceptions),
            read_shapes(archive),
        )


def parse_coordinate(value: str) -> Optional[float]:
    return round(float(value), COORDINATE_DECIMALS) if value else None


def parse_color(value: str) -> Optional[str]:
    return f"#{value.upper()}" if HEX_COLOR.fullmatch(value) else None


def parse_minute(value: str) -> int:
    match = GTFS_TIME.fullmatch(value)
    if not match:
        raise FeedError(f"stop_times.txt has an invalid time: {value!r}")
    hours, minutes, _ = map(int, match.groups())
    return hours * 60 + minutes


def parse_date(value: str) -> int:
    if not GTFS_DATE.fullmatch(value):
        raise FeedError(f"invalid GTFS date: {value!r}")
    return int(value)


def parse_weekdays(row: dict[str, str]) -> str:
    weekdays = "".join(row[column] for column in WEEKDAY_COLUMNS)
    if not re.fullmatch(r"[01]{7}", weekdays):
        raise FeedError(f"calendar.txt service {row['service_id']} has invalid weekday flags: {weekdays}")
    return weekdays


def local_id(gtfs_id: str) -> str:
    return gtfs_id.split("_", 1)[-1]


def fetch_ctan_json(url: str) -> Any:
    failure: Exception = FeedError(url)
    for attempt in range(TOWN_REQUEST_ATTEMPTS):
        if attempt:
            time.sleep(0.5 * 2 ** (attempt - 1))
        try:
            with urllib.request.urlopen(url, timeout=TOWN_REQUEST_TIMEOUT_SECONDS) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code in NO_DATA_STATUSES:
                return None
            failure = error
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            failure = error
    raise FeedError(f"{url} failed after {TOWN_REQUEST_ATTEMPTS} attempts: {failure!r}")


def parse_town(record: Any) -> Optional[Town]:
    if not isinstance(record, dict):
        return None
    fields = [str(record.get(key) or "").strip() for key in ("idNucleo", "nucleo", "municipio", "idZona")]
    town_id, name, municipality, zone = fields
    if not (town_id and name and municipality) or zone in ("", PLACEHOLDER_ZONE):
        return None
    return Town(town_id, name, municipality, zone)


def read_listed_towns(fetch: FetchJson, consortium: int) -> dict[str, Town]:
    response = fetch(f"{CTAN_API}/{consortium}/paradas")
    rows = response.get("paradas") if isinstance(response, dict) else None
    if not isinstance(rows, list):
        raise FeedError(f"/Consorcios/{consortium}/paradas has no paradas list")
    listed = {}
    for row in rows:
        town = parse_town(row)
        if town and isinstance(row, dict):
            listed[str(row.get("idParada", "")).strip()] = town
    return listed


def read_stop_town(fetch: FetchJson, consortium: int, stop_id: str) -> Optional[Town]:
    try:
        return parse_town(fetch(f"{CTAN_API}/{consortium}/paradas/{stop_id}"))
    except FeedError as error:
        print(f"warning: {error}", file=sys.stderr)
        return None


def nearest_town(stop: Stop, located: list[tuple[Stop, Town]]) -> Optional[Town]:
    if stop.lat is None or stop.lon is None:
        return None
    nearest, nearest_squared = None, NEARBY_TOWN_METERS * NEARBY_TOWN_METERS
    for neighbor, town in located:
        if neighbor.lat is None or neighbor.lon is None:
            continue
        north = (neighbor.lat - stop.lat) * METERS_PER_DEGREE_LAT
        east = (neighbor.lon - stop.lon) * METERS_PER_DEGREE_LON_IN_ANDALUSIA
        squared = north * north + east * east
        if squared < nearest_squared:
            nearest, nearest_squared = town, squared
    return nearest


def resolve_stop_towns(
    consortium: int,
    stops: list[Stop],
    fetch: FetchJson = fetch_ctan_json,
    budget_seconds: float = TOWN_DETAIL_BUDGET_SECONDS,
) -> dict[str, StopTown]:
    listed = read_listed_towns(fetch, consortium)
    ids = {stop.id: local_id(stop.id) for stop in stops}
    unlisted = [stop for stop in stops if ids[stop.id] not in listed]
    deadline = time.monotonic() + budget_seconds
    skipped = []

    def read_detail(stop: Stop) -> Optional[Town]:
        if time.monotonic() >= deadline:
            skipped.append(stop.id)
            return None
        return read_stop_town(fetch, consortium, ids[stop.id])

    with ThreadPoolExecutor(TOWN_REQUEST_WORKERS) as pool:
        detailed = list(pool.map(read_detail, unlisted))
    if skipped:
        print(f"warning: consortium {consortium} used {budget_seconds} s, skipped {len(skipped)} stop requests", file=sys.stderr)
    detail_of = {stop.id: town for stop, town in zip(unlisted, detailed)}
    located = [(stop, listed[ids[stop.id]]) for stop in stops if ids[stop.id] in listed]
    resolved = {}
    for stop in stops:
        if ids[stop.id] in listed:
            resolved[stop.id] = StopTown(listed[ids[stop.id]], LISTED)
        elif detail_of[stop.id]:
            resolved[stop.id] = StopTown(detail_of[stop.id], STOP_DETAIL)
        elif nearby := nearest_town(stop, located):
            resolved[stop.id] = StopTown(nearby, NEARBY)
        else:
            resolved[stop.id] = StopTown(None, UNKNOWN)
    return resolved


def ctan_towns(city: str, stops: list[Stop]) -> dict[str, StopTown]:
    return resolve_stop_towns(CITY_CONSORTIA[city], stops)


def no_towns(city: str, stops: list[Stop]) -> dict[str, StopTown]:
    return {stop.id: StopTown(None, UNKNOWN) for stop in stops}


def simplify(points: list[tuple[float, float]], tolerance_meters: float) -> list[tuple[float, float]]:
    if len(points) < 3:
        return points
    projected = [(lon * METERS_PER_DEGREE_LON_IN_ANDALUSIA, lat * METERS_PER_DEGREE_LAT) for lat, lon in points]
    tolerance_squared = tolerance_meters * tolerance_meters
    keep = {0, len(points) - 1}
    pending = [(0, len(points) - 1)]
    while pending:
        first, last = pending.pop()
        farthest, farthest_distance = None, tolerance_squared
        for index in range(first + 1, last):
            distance = squared_distance_to_segment(projected[index], projected[first], projected[last])
            if distance > farthest_distance:
                farthest, farthest_distance = index, distance
        if farthest is not None:
            keep.add(farthest)
            pending += [(first, farthest), (farthest, last)]
    return [points[index] for index in sorted(keep)]


def squared_distance_to_segment(point, start, end) -> float:
    (px, py), (ax, ay), (bx, by) = point, start, end
    dx, dy = bx - ax, by - ay
    length_squared = dx * dx + dy * dy
    t = 0.0 if length_squared == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_squared))
    cx, cy = ax + t * dx - px, ay + t * dy - py
    return cx * cx + cy * cy


def encode_polyline(points: list[tuple[float, float]]) -> str:
    encoded = []
    previous_lat = previous_lon = 0
    for lat, lon in points:
        lat_e5, lon_e5 = round(lat * 1e5), round(lon * 1e5)
        for delta in (lat_e5 - previous_lat, lon_e5 - previous_lon):
            value = ~(delta << 1) if delta < 0 else delta << 1
            while value >= 0x20:
                encoded.append(chr((0x20 | (value & 0x1F)) + 63))
                value >>= 5
            encoded.append(chr(value + 63))
        previous_lat, previous_lon = lat_e5, lon_e5
    return "".join(encoded)


def date_key(day: date) -> int:
    return day.year * 10000 + day.month * 100 + day.day


def date_of(key: int) -> date:
    return date(key // 10000, key // 100 % 100, key % 100)


def read_holidays(path: Path = HOLIDAYS_FILE) -> frozenset[int]:
    try:
        days = json.loads(path.read_text(encoding="utf-8"))["dates"]
        holidays = frozenset(date_key(date.fromisoformat(day)) for day in days)
    except (KeyError, TypeError, ValueError) as error:
        raise FeedError(f"{path.name} is not a list of ISO dates under \"dates\": {error!r}") from error
    if not holidays:
        raise FeedError(f"{path.name} has no dates")
    return holidays


def holidays_run_out_by(holidays: frozenset[int], today: date) -> Optional[date]:
    last = max(holidays)
    return date_of(last) if last < date_key(today + timedelta(days=HOLIDAYS_WARNING_DAYS)) else None


def build_city(
    feed: Feed,
    city: str,
    agency_id: str,
    holidays: frozenset[int] = frozenset(),
    resolve_towns: TownResolver = no_towns,
) -> tuple[dict, dict[str, StopTown]]:
    routes = sorted((route for route in feed.routes if route.agency_id == agency_id), key=lambda route: route.id)
    if not routes:
        raise FeedError(f"agency {agency_id} for {city} has no routes in the feed")
    route_index = {route.id: index for index, route in enumerate(routes)}
    trips = [trip for trip in feed.trips if trip.route_id in route_index and len(feed.stop_times.get(trip.id, [])) >= 2]

    stop_ids = sorted({stop_time.stop_id for trip in trips for stop_time in feed.stop_times[trip.id]})
    stop_towns = resolve_towns(city, [feed.stops[stop_id] for stop_id in stop_ids])
    towns = sorted({stop_town.town for stop_town in stop_towns.values() if stop_town.town}, key=lambda town: (len(town.id), town.id))
    town_index = {town.id: index for index, town in enumerate(towns)}
    service_ids = sorted({trip.service_id for trip in trips})
    encoded_shapes = {
        shape_id: encode_polyline(simplify(feed.shapes[shape_id], SHAPE_TOLERANCE_METERS))
        for shape_id in {trip.shape_id for trip in trips}
        if shape_id in feed.shapes
    }
    shapes = list(dict.fromkeys(encoded_shapes[shape_id] for shape_id in sorted(encoded_shapes)))
    stop_index = {stop_id: index for index, stop_id in enumerate(stop_ids)}
    service_index = {service_id: index for index, service_id in enumerate(service_ids)}
    shape_position = {shape: index for index, shape in enumerate(shapes)}
    shape_index = {shape_id: shape_position[shape] for shape_id, shape in encoded_shapes.items()}

    departures_by_pattern = defaultdict(list)
    for trip in trips:
        stop_times = feed.stop_times[trip.id]
        start = stop_times[0].minute
        last = len(stop_times) - 1
        pattern = (
            route_index[trip.route_id],
            trip.direction,
            shape_index.get(trip.shape_id),
            tuple(stop_index[stop_time.stop_id] for stop_time in stop_times),
            tuple(stop_time.minute - start for stop_time in stop_times),
            tuple(position for position, stop_time in enumerate(stop_times) if position == last or not stop_time.can_board),
        )
        departures_by_pattern[pattern].append((start, service_index[trip.service_id]))

    patterns = sorted(departures_by_pattern, key=lambda pattern: tuple(-1 if part is None else part for part in pattern))
    trip_rows = [
        [pattern_index, service, start]
        for pattern_index, pattern in enumerate(patterns)
        for start, service in sorted(departures_by_pattern[pattern])
    ]

    document = {
        "version": SCHEMA_VERSION,
        "city": city,
        "agency": agency_id,
        "timezone": feed.timezones[agency_id],
        "routes": [[local_id(route.id), route.short_name, route.long_name, route.color, route.text_color] for route in routes],
        "stops": [
            [local_id(stop.id), stop.name, stop.lat, stop.lon, stop_town_index(stop_towns[stop.id], town_index)]
            for stop in (feed.stops[stop_id] for stop_id in stop_ids)
        ],
        "towns": [list(town) for town in towns],
        "services": [service_row(feed, service_id, holidays) for service_id in service_ids],
        "patterns": [list(pattern[:3]) + [list(part) for part in pattern[3:]] for pattern in patterns],
        "trips": trip_rows,
        "shapes": shapes,
    }
    return document, stop_towns


def stop_town_index(stop_town: StopTown, town_index: dict[str, int]) -> Optional[int]:
    return town_index[stop_town.town.id] if stop_town.town else None


def service_row(feed: Feed, service_id: str, holidays: frozenset[int] = frozenset()) -> list:
    calendar = feed.calendars.get(service_id)
    exceptions = feed.exceptions.get(service_id, {})
    added = {day for day, kind in exceptions.items() if kind == EXCEPTION_ADDED}
    if calendar and calendar.weekdays[SUNDAY] == "1":
        added |= {
            holiday
            for holiday in holidays
            if calendar.start <= holiday <= calendar.end
            and calendar.weekdays[date_of(holiday).weekday()] != "1"
            and exceptions.get(holiday) != EXCEPTION_REMOVED
        }
    return [
        calendar.weekdays if calendar else "0000000",
        calendar.start if calendar else None,
        calendar.end if calendar else None,
        sorted(added),
        sorted(day for day, kind in exceptions.items() if kind == EXCEPTION_REMOVED),
    ]


def serialize(document: dict) -> bytes:
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def write_atomically(path: Path, content: bytes) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_bytes(content)
    os.replace(temporary, path)


def generate(
    zip_path: Path,
    out_dir: Path,
    cities: dict[str, str] = CITY_AGENCIES,
    holidays: Optional[frozenset[int]] = None,
    resolve_towns: TownResolver = no_towns,
) -> list[dict]:
    feed = read_feed(zip_path)
    holidays = read_holidays() if holidays is None else holidays
    built = {
        city: build_city(feed, city, agency_id, holidays if city in HOLIDAY_CITIES else frozenset(), resolve_towns)
        for city, agency_id in cities.items()
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    report = []
    for city, (document, stop_towns) in built.items():
        content = serialize(document)
        write_atomically(out_dir / f"{city}.json", content)
        report.append(
            {
                "city": city,
                "routes": len(document["routes"]),
                "stops": len(document["stops"]),
                "patterns": len(document["patterns"]),
                "trips": len(document["trips"]),
                "town_sources": Counter(stop_town.source for stop_town in stop_towns.values()),
                "raw_bytes": len(content),
                "gzip_bytes": len(gzip.compress(content, compresslevel=9, mtime=0)),
            }
        )
    return report


def format_report(report: list[dict]) -> str:
    lines = [
        "| City | Routes | Stops | Patterns | Trips | Raw KB | Gzip KB |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in report:
        lines.append(
            f"| {row['city']} | {row['routes']} | {row['stops']} | {row['patterns']} | {row['trips']} "
            f"| {row['raw_bytes'] / 1024:.1f} | {row['gzip_bytes'] / 1024:.1f} |"
        )
    lines += [
        "",
        "| City | Town from list | Town from stop | Town from nearby stop | No town |",
        "|---|---:|---:|---:|---:|",
    ]
    for row in report:
        lines.append(f"| {row['city']} | " + " | ".join(str(row["town_sources"][source]) for source in TOWN_SOURCES) + " |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Write one bus-data JSON per city from the CTAN unified GTFS zip.")
    parser.add_argument("gtfs_zip", type=Path)
    parser.add_argument("out_dir", type=Path)
    args = parser.parse_args()
    print(format_report(generate(args.gtfs_zip, args.out_dir, resolve_towns=ctan_towns)))
    last_holiday = holidays_run_out_by(read_holidays(), date.today())
    if last_holiday:
        print(f"warning: holidays.json ends on {last_holiday}, add the next year", file=sys.stderr)


if __name__ == "__main__":
    main()
