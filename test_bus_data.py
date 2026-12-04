import contextlib
import io
import json
import tempfile
import unittest
import zipfile
from datetime import date, datetime
from pathlib import Path

from generate import CTAN_API, FeedError, Stop, Town, generate, resolve_stop_towns
from reader import decode_polyline, next_departures, stop_town

FIXTURE = Path(__file__).parent / "fixture"
FIXTURE_CITIES = {"cadiz": "CMTBC", "seville": "CTMAS"}


def zip_fixture(zip_path: Path, reverse_rows: bool = False) -> Path:
    with zipfile.ZipFile(zip_path, "w") as archive:
        for table in sorted(FIXTURE.glob("*.txt")):
            header, *rows = table.read_text(encoding="utf-8").splitlines()
            archive.writestr(table.name, "\n".join([header, *(reversed(rows) if reverse_rows else rows)]) + "\n")
    return zip_path


def town_record(stop_id: str, town_id: str, name: str, municipality: str, zone: str) -> dict:
    return {"idParada": stop_id, "idNucleo": town_id, "nucleo": name, "municipio": municipality, "idZona": zone}


def fake_ctan(responses: dict):
    def fetch(url: str):
        response = responses[url.removeprefix(f"{CTAN_API}/")]
        if isinstance(response, Exception):
            raise response
        return response

    return fetch


FIXTURE_TOWNS = {
    "2/paradas": {
        "paradas": [
            town_record("1", "1", "Cádiz", "Cádiz", "A"),
            town_record("3", "9", "Camposoto", "San Fernando", "--"),
        ]
    },
    "2/paradas/2": town_record("2", "20", "Puerto Real", "Puerto Real", "E"),
    "2/paradas/3": None,
    "2/paradas/4": FeedError("CTAN is down"),
    "1/paradas": {"paradas": [town_record("1", "50", "Sevilla", "Sevilla", "A")]},
    "1/paradas/2": town_record("2", "50", "Sevilla", "Sevilla", "A"),
}


def fixture_towns(city: str, stops: list[Stop]) -> dict:
    consortium = {"cadiz": 2, "seville": 1}[city]
    return resolve_stop_towns(consortium, stops, fake_ctan(FIXTURE_TOWNS))


def generate_fixture(directory: Path, cities: dict = FIXTURE_CITIES, reverse_rows: bool = False) -> Path:
    out_dir = directory / "out"
    with contextlib.redirect_stderr(io.StringIO()):
        generate(zip_fixture(directory / "gtfs.zip", reverse_rows), out_dir, cities, resolve_towns=fixture_towns)
    return out_dir


class BusDataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workspace = tempfile.TemporaryDirectory()
        out_dir = generate_fixture(Path(cls.workspace.name))
        cls.cadiz = json.loads((out_dir / "cadiz.json").read_bytes())

    @classmethod
    def tearDownClass(cls):
        cls.workspace.cleanup()

    def departures_on(self, stop_id: str, day: str) -> list[str]:
        service_day = date.fromisoformat(day)
        departures = next_departures(self.cadiz, stop_id, datetime.fromisoformat(f"{day}T00:00"), limit=100)
        return [f"{departure.at:%H:%M} {departure.route}" for departure in departures if departure.at.date() == service_day]

    def test_trip_past_midnight_departs_on_the_next_calendar_day(self):
        self.assertEqual(self.departures_on("3", "2026-11-28"), ["00:10 M-010"])
        self.assertEqual(self.departures_on("3", "2026-11-29"), [])

    def test_next_departures_late_at_night_include_the_trip_past_midnight(self):
        departures = next_departures(self.cadiz, "3", datetime(2026, 11, 27, 23, 55), limit=1)
        self.assertEqual([(departure.at, departure.route) for departure in departures], [(datetime(2026, 11, 28, 0, 10), "M-010")])

    def test_calendar_dates_removal_cancels_the_service_on_that_date(self):
        self.assertEqual(self.departures_on("1", "2026-12-07"), ["08:00 M-010", "23:50 M-010"])
        self.assertEqual(self.departures_on("1", "2026-12-08"), [])

    def test_calendar_dates_addition_runs_the_service_only_on_that_date(self):
        self.assertEqual(self.departures_on("3", "2026-12-08"), ["00:10 M-010", "10:00 M-011"])
        self.assertEqual(self.departures_on("3", "2026-12-09"), [])

    def test_no_departure_where_boarding_is_not_allowed(self):
        self.assertEqual(self.departures_on("1", "2026-11-27"), ["08:00 M-010", "23:50 M-010"])
        self.assertEqual(self.departures_on("2", "2026-11-27"), [])
        self.assertEqual(self.departures_on("4", "2026-11-28"), [])

    def test_destination_is_the_last_stop_of_the_trip(self):
        departures = next_departures(self.cadiz, "1", datetime(2026, 11, 27, 7, 0), limit=2)
        self.assertEqual([departure.destination for departure in departures], ["Los Mochos,1", "Sin Coordenadas"])

    def test_routes_belong_to_the_city_agency_and_keep_their_colors(self):
        self.assertEqual(
            self.cadiz["routes"],
            [
                ["2", "M-010", "Cádiz-San Fernando", "#FF0000", "#FFFFFF"],
                ["3", "M-011", "Cádiz-Camposoto", None, None],
            ],
        )

    def test_stops_keep_unescaped_quotes_commas_and_missing_coordinates(self):
        self.assertEqual(
            self.cadiz["stops"],
            [
                ["1", "Plaza De España", 36.53325, -6.29328, 0],
                ["2", 'Oasis " Viveros " (V)', 36.52, -6.28, 1],
                ["3", "Los Mochos,1", 36.51, -6.27, None],
                ["4", "Sin Coordenadas", None, None, None],
            ],
        )

    def test_towns_hold_each_town_once_sorted_by_id(self):
        self.assertEqual(self.cadiz["towns"], [["1", "Cádiz", "Cádiz", "A"], ["20", "Puerto Real", "Puerto Real", "E"]])

    def test_reader_gives_the_town_of_a_stop_and_none_when_unknown(self):
        self.assertEqual(stop_town(self.cadiz, "2"), Town("20", "Puerto Real", "Puerto Real", "E"))
        self.assertIsNone(stop_town(self.cadiz, "3"))

    def test_reader_accepts_a_file_without_towns(self):
        old_file = {"stops": [["1", "Plaza De España", 36.53325, -6.29328]]}
        self.assertIsNone(stop_town(old_file, "1"))

    def test_shapes_drop_collinear_points_and_keep_corners(self):
        shapes_by_route = {
            self.cadiz["routes"][pattern[0]][1]: pattern[2] for pattern in self.cadiz["patterns"]
        }
        self.assertEqual(
            decode_polyline(self.cadiz["shapes"][shapes_by_route["M-010"]]),
            [(36.5, -6.3), (36.52, -6.3), (36.52, -6.28)],
        )
        self.assertIsNone(shapes_by_route["M-011"])

    def test_output_is_byte_identical_across_runs_and_row_order(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second, \
                tempfile.TemporaryDirectory() as reordered:
            outputs = [
                generate_fixture(Path(first)),
                generate_fixture(Path(second)),
                generate_fixture(Path(reordered), reverse_rows=True),
            ]
            for city in FIXTURE_CITIES:
                contents = {(out_dir / f"{city}.json").read_bytes() for out_dir in outputs}
                self.assertEqual(len(contents), 1, city)

    def test_unknown_agency_fails_instead_of_writing_an_empty_city(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(FeedError):
                generate_fixture(Path(directory), {"cadiz": "NOT_IN_FEED"})
            self.assertFalse((Path(directory) / "out").exists())


def stop_at(stop_id: str, lat: float, lon: float) -> Stop:
    return Stop(f"2_{stop_id}", f"Stop {stop_id}", lat, lon)


class ResolveStopTownsTest(unittest.TestCase):
    CADIZ = Town("1", "Cádiz", "Cádiz", "A")
    PUERTO_REAL = Town("20", "Puerto Real", "Puerto Real", "E")

    def resolve(self, stops: list[Stop], responses: dict) -> dict:
        with contextlib.redirect_stderr(io.StringIO()):
            return resolve_stop_towns(2, stops, fake_ctan({"2/paradas": {"paradas": []}, **responses}))

    def test_a_listed_stop_takes_the_town_of_the_list(self):
        resolved = self.resolve(
            [stop_at("1", 36.5, -6.2)], {"2/paradas": {"paradas": [town_record("1", "1", "Cádiz", "Cádiz", "A")]}}
        )
        self.assertEqual(resolved["2_1"], (self.CADIZ, "listed"))

    def test_an_unlisted_stop_asks_ctan_for_the_stop(self):
        resolved = self.resolve([stop_at("2", 36.5, -6.2)], {"2/paradas/2": town_record("2", "20", "Puerto Real", "Puerto Real", "E")})
        self.assertEqual(resolved["2_2"], (self.PUERTO_REAL, "stop"))

    def test_a_town_with_a_placeholder_zone_or_no_municipality_does_not_count(self):
        listed = [town_record("1", "1", "Cádiz", "Cádiz", "--"), town_record("2", "1", "Cádiz", " ", "A")]
        resolved = self.resolve(
            [stop_at("1", 36.5, -6.2), stop_at("2", 36.6, -6.2)],
            {"2/paradas": {"paradas": listed}, "2/paradas/1": None, "2/paradas/2": None},
        )
        self.assertEqual({stop_town.source for stop_town in resolved.values()}, {"none"})

    def test_a_stop_ctan_does_not_know_takes_the_town_of_a_listed_stop_within_300_meters(self):
        listed = {"2/paradas": {"paradas": [town_record("1", "1", "Cádiz", "Cádiz", "A")]}}
        resolved = self.resolve(
            [stop_at("1", 36.5, -6.2), stop_at("2", 36.5025, -6.2), stop_at("3", 36.504, -6.2)],
            {**listed, "2/paradas/2": None, "2/paradas/3": None},
        )
        self.assertEqual(resolved["2_2"], (self.CADIZ, "nearby"))
        self.assertEqual(resolved["2_3"], (None, "none"))

    def test_a_failed_request_falls_back_to_the_nearby_town_and_warns(self):
        listed = {"2/paradas": {"paradas": [town_record("1", "1", "Cádiz", "Cádiz", "A")]}}
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            resolved = resolve_stop_towns(
                2,
                [stop_at("1", 36.5, -6.2), stop_at("2", 36.5, -6.2)],
                fake_ctan({**listed, "2/paradas/2": FeedError("CTAN is down")}),
            )
        self.assertEqual(resolved["2_2"], (self.CADIZ, "nearby"))
        self.assertIn("CTAN is down", stderr.getvalue())

    def test_an_exhausted_budget_skips_the_stop_requests_and_warns(self):
        listed = {"2/paradas": {"paradas": [town_record("1", "1", "Cádiz", "Cádiz", "A")]}}
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            resolved = resolve_stop_towns(
                2, [stop_at("1", 36.5, -6.2), stop_at("2", 36.5, -6.2)], fake_ctan(listed), budget_seconds=0
            )
        self.assertEqual(resolved["2_2"], (self.CADIZ, "nearby"))
        self.assertIn("skipped 1 stop requests", stderr.getvalue())

    def test_a_stop_without_coordinates_has_no_nearby_town(self):
        resolved = self.resolve([Stop("2_2", "Stop 2", None, None)], {"2/paradas/2": None})
        self.assertEqual(resolved["2_2"], (None, "none"))

    def test_a_failed_list_stops_the_build(self):
        with self.assertRaises(FeedError):
            resolve_stop_towns(2, [stop_at("1", 36.5, -6.2)], fake_ctan({"2/paradas": FeedError("CTAN is down")}))
        with self.assertRaises(FeedError):
            resolve_stop_towns(2, [stop_at("1", 36.5, -6.2)], fake_ctan({"2/paradas": {"unexpected": []}}))
