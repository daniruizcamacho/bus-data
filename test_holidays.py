import json
import tempfile
import unittest
import zipfile
from datetime import date, datetime
from pathlib import Path

from generate import HOLIDAY_CITIES, FeedError, generate, holidays_run_out_by, read_holidays
from reader import next_departures

AGENCIES = "agency_id,agency_name,agency_url,agency_timezone\nCTAG,Granada,https://example.org,Europe/Madrid\nCMTBC,Cadiz,https://example.org,Europe/Madrid\n"
ROUTES = "route_id,agency_id,route_short_name,route_long_name,route_type,route_color,route_text_color\n3_1,CTAG,M-100,Granada-Armilla,3,,\n2_1,CMTBC,M-010,Cadiz-San Fernando,3,,\n"
TRIPS = "route_id,service_id,trip_id,direction_id,shape_id\n" + "".join(
    f"{route}_1,{prefix}_{service},{prefix}_{service}_T,0,\n"
    for route, prefix in (("3", "3"), ("2", "2"))
    for service in ("LAB", "SAB", "DOM", "OLD", "REM", "EVE")
)
STOPS = 'stop_id,stop_name,stop_lat,stop_lon\n3_1,"Plaza",37.1,-3.6\n3_2,"Armilla",37.2,-3.7\n2_1,"Cadiz",36.5,-6.3\n2_2,"San Fernando",36.4,-6.2\n'
STOP_TIMES = "trip_id,arrival_time,departure_time,stop_id,stop_sequence,pickup_type,drop_off_type\n" + "".join(
    f"{prefix}_{service}_T,{hour}:00:00,{hour}:00:00,{prefix}_1,1,0,0\n{prefix}_{service}_T,{hour}:30:00,{hour}:30:00,{prefix}_2,2,0,0\n"
    for prefix in ("3", "2")
    for service, hour in (("LAB", "08"), ("SAB", "09"), ("DOM", "10"), ("OLD", "11"), ("REM", "12"), ("EVE", "13"))
)
SHAPES = "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\n"
CALENDAR_HEADER = "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
CALENDAR = "".join(
    f"{prefix}_{service},{','.join(days)},{start},{end}\n"
    for prefix in ("3", "2")
    for service, days, start, end in (
        ("LAB", "1111100", 20261101, 20261231),
        ("SAB", "0000010", 20261101, 20261231),
        ("DOM", "0000001", 20261101, 20261231),
        ("OLD", "0000001", 20260101, 20261130),
        ("REM", "0000001", 20261101, 20261231),
        ("EVE", "0000011", 20261101, 20261231),
    )
)
CALENDAR_DATES = "service_id,date,exception_type\n3_REM,20261208,2\n3_DOM,20261224,1\n"
HOLIDAYS = frozenset({20261102, 20261107, 20261108, 20261207, 20261208, 20261225})
CITIES = {"granada": "CTAG", "cadiz": "CMTBC"}


def generate_cities(directory: Path, holidays: frozenset = HOLIDAYS) -> dict:
    zip_path = directory / "gtfs.zip"
    tables = {
        "agency": AGENCIES, "routes": ROUTES, "trips": TRIPS, "stops": STOPS, "stop_times": STOP_TIMES,
        "shapes": SHAPES, "calendar": CALENDAR_HEADER + CALENDAR, "calendar_dates": CALENDAR_DATES,
    }
    with zipfile.ZipFile(zip_path, "w") as archive:
        for name, content in tables.items():
            archive.writestr(f"{name}.txt", content)
    generate(zip_path, directory / "out", CITIES, holidays)
    return {city: json.loads((directory / "out" / f"{city}.json").read_bytes()) for city in CITIES}


def services_by_trip(document: dict) -> dict:
    return dict(zip(("DOM", "EVE", "LAB", "OLD", "REM", "SAB"), document["services"]))


class GeneratedHolidaysTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workspace = tempfile.TemporaryDirectory()
        cls.documents = generate_cities(Path(cls.workspace.name))
        cls.granada = services_by_trip(cls.documents["granada"])
        cls.cadiz = services_by_trip(cls.documents["cadiz"])

    @classmethod
    def tearDownClass(cls):
        cls.workspace.cleanup()

    def test_sunday_service_runs_on_a_weekday_holiday(self):
        self.assertEqual(self.granada["DOM"][3], [20261102, 20261107, 20261207, 20261208, 20261224, 20261225])

    def test_sunday_service_runs_on_a_saturday_holiday(self):
        self.assertIn(20261107, self.granada["DOM"][3])

    def test_a_holiday_on_a_sunday_adds_nothing(self):
        self.assertNotIn(20261108, self.granada["DOM"][3])

    def test_services_that_do_not_run_on_sundays_get_no_holiday(self):
        self.assertEqual(self.granada["LAB"][3], [])
        self.assertEqual(self.granada["SAB"][3], [])

    def test_a_service_that_runs_on_saturdays_and_sundays_gets_only_the_other_days(self):
        self.assertEqual(self.granada["EVE"][3], [20261102, 20261207, 20261208, 20261225])

    def test_dates_outside_the_service_period_are_not_added(self):
        self.assertEqual(self.granada["OLD"][3], [20261102, 20261107])

    def test_a_date_that_the_feed_removes_stays_removed(self):
        self.assertEqual(self.granada["REM"][4], [20261208])
        self.assertNotIn(20261208, self.granada["REM"][3])

    def test_dates_that_the_feed_adds_are_kept_once_and_sorted(self):
        added = self.granada["DOM"][3]
        self.assertEqual(added, sorted(set(added)))
        self.assertIn(20261224, added)

    def test_areas_outside_the_holiday_list_keep_the_feed_dates(self):
        self.assertNotIn("cadiz", HOLIDAY_CITIES)
        self.assertEqual(self.cadiz["DOM"][3], [])
        self.assertEqual(self.cadiz["EVE"][3], [])

    def test_the_sunday_trip_departs_on_a_holiday_weekday_in_the_reader(self):
        departures = next_departures(self.documents["granada"], "1", datetime(2026, 12, 8, 0, 0), limit=20)
        on_holiday = [f"{item.at:%H:%M}" for item in departures if item.at.date() == date(2026, 12, 8)]
        self.assertIn("10:00", on_holiday)
        self.assertNotIn("09:00", on_holiday)


class HolidaysFileTest(unittest.TestCase):
    def test_every_area_without_holidays_in_the_feed_is_listed(self):
        self.assertEqual(HOLIDAY_CITIES, {"granada", "gibraltar", "almeria", "huelva", "cordoba"})

    def test_the_file_has_the_twelve_regional_dates_of_each_year_in_order(self):
        keys = sorted(read_holidays())
        self.assertEqual(keys, sorted(set(keys)))
        for year in (2026, 2027):
            self.assertEqual(len([key for key in keys if key // 10000 == year]), 12, year)

    def test_the_file_matches_the_published_calendars(self):
        keys = read_holidays()
        for day in (20260228, 20261102, 20261207, 20270301, 20270816, 20271101, 20271206):
            self.assertIn(day, keys)
        for day in (20261101, 20261206, 20270228, 20270815):
            self.assertNotIn(day, keys)

    def test_an_invalid_date_fails_instead_of_dropping_holidays(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "holidays.json"
            path.write_text('{"dates": ["2026-12-08", "2026-13-01"]}', encoding="utf-8")
            with self.assertRaises(FeedError):
                read_holidays(path)

    def test_an_empty_list_fails_instead_of_dropping_holidays(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "holidays.json"
            path.write_text('{"dates": []}', encoding="utf-8")
            with self.assertRaises(FeedError):
                read_holidays(path)

    def test_a_warning_date_appears_when_the_list_ends_within_60_days(self):
        holidays = frozenset({20271225})
        self.assertEqual(holidays_run_out_by(holidays, date(2027, 11, 1)), date(2027, 12, 25))
        self.assertIsNone(holidays_run_out_by(holidays, date(2027, 10, 1)))


if __name__ == "__main__":
    unittest.main()
