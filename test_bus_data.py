import json
import tempfile
import unittest
import zipfile
from datetime import date, datetime
from pathlib import Path

from generate import FeedError, generate
from reader import decode_polyline, next_departures

FIXTURE = Path(__file__).parent / "fixture"
FIXTURE_CITIES = {"cadiz": "CMTBC", "seville": "CTMAS"}


def zip_fixture(zip_path: Path, reverse_rows: bool = False) -> Path:
    with zipfile.ZipFile(zip_path, "w") as archive:
        for table in sorted(FIXTURE.glob("*.txt")):
            header, *rows = table.read_text(encoding="utf-8").splitlines()
            archive.writestr(table.name, "\n".join([header, *(reversed(rows) if reverse_rows else rows)]) + "\n")
    return zip_path


def generate_fixture(directory: Path, cities: dict = FIXTURE_CITIES, reverse_rows: bool = False) -> Path:
    out_dir = directory / "out"
    generate(zip_fixture(directory / "gtfs.zip", reverse_rows), out_dir, cities)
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
                ["1", "Plaza De España", 36.53325, -6.29328],
                ["2", 'Oasis " Viveros " (V)', 36.52, -6.28],
                ["3", "Los Mochos,1", 36.51, -6.27],
                ["4", "Sin Coordenadas", None, None],
            ],
        )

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
