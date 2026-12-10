import json
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path

from pages import build_site, departures_by_day, format_place_name, group_days, label_line, readable_text_on, sample_week

WEEKDAYS = "1111100"
SATURDAY = "0000010"
SUNDAY = "0000001"


def city_data() -> dict:
    return {
        "version": 1,
        "city": "cadiz",
        "routes": [["3", "M-010", "Cádiz-San Fernando Por León Herrero", "#00FFFF", "#FFFFFF"]],
        "stops": [
            ["232", "Plaza De España", 36.5, -6.29, 0],
            ["10", "Hospital Puerta Del Mar V", 36.51, -6.28, 0],
            ["11", "Hospital Puerta Del Mar", 36.51, -6.28, 0],
            ["50", "Hospital S. Carlos", 36.47, -6.2, 1],
        ],
        "towns": [["1", "Cádiz", "Cádiz", "A"], ["2", "San Fernando", "San Fernando", "B"]],
        "services": [
            [WEEKDAYS, 20260101, 20261231, [], []],
            [SATURDAY, 20260101, 20261231, [], []],
            [SUNDAY, 20260101, 20261231, [20261208], []],
        ],
        "patterns": [
            [0, 0, None, [0, 1, 3], [0, 10, 30], [2]],
            [0, 1, None, [2, 0], [0, 10], [1]],
        ],
        "trips": [[0, 0, 400], [0, 0, 1445], [0, 1, 600], [1, 2, 500]],
        "shapes": [],
    }


class FormatTest(unittest.TestCase):
    def test_place_names_read_like_a_stop_sign(self):
        self.assertEqual(format_place_name("Hospital Puerta Del Mar"), "Hospital Puerta del Mar")
        self.assertEqual(format_place_name("Cádiz-El Puerto De Santa María"), "Cádiz-El Puerto de Santa María")
        self.assertEqual(format_place_name("Venta El Cepo"), "Venta El Cepo")
        self.assertEqual(format_place_name("CALLE DE LA PAZ"), "Calle de la Paz")

    def test_sevilla_names_give_the_printed_line_code(self):
        self.assertEqual(label_line("1210", "M-121 Alcalá De Guadaíra -Sevilla"), ("M-121", "Alcalá De Guadaíra -Sevilla"))
        self.assertEqual(label_line("M-010", "Cádiz-San Fernando"), ("M-010", "Cádiz-San Fernando"))

    def test_badge_text_is_the_more_readable_of_black_and_white(self):
        self.assertEqual(readable_text_on("#00FFFF"), "#000000")
        self.assertEqual(readable_text_on("#0000FF"), "#FFFFFF")


class TimetableTest(unittest.TestCase):
    def test_days_with_the_same_departures_share_one_label(self):
        weekday, friday, saturday, sunday = [60], [60, 120], [90], []
        labels = [(group.label, group.times) for group in group_days([weekday] * 4 + [friday, saturday, sunday])]
        self.assertEqual(
            labels,
            [("Lunes a jueves", weekday), ("Viernes", friday), ("Sábados", saturday), ("Domingos y festivos", sunday)],
        )
        self.assertEqual([group.label for group in group_days([[60]] * 7)], ["Todos los días"])

    def test_the_sample_week_skips_holidays(self):
        week = sample_week(city_data(), date(2026, 12, 7))
        self.assertEqual(week[1], date(2026, 12, 15))
        self.assertEqual(week[0], date(2026, 12, 7))

    def test_a_trip_after_midnight_counts_on_the_next_calendar_day(self):
        data = city_data()
        table = departures_by_day(data, sample_week(data, date(2026, 12, 7)))
        monday, tuesday, saturday = 0, 1, 5
        at_head = table[(0, 0, 3)]
        self.assertEqual(at_head[monday], [400])
        self.assertEqual(at_head[tuesday], [5, 400])
        self.assertEqual(at_head[saturday], [5, 600])

    def test_nobody_boards_at_the_destination(self):
        data = city_data()
        table = departures_by_day(data, sample_week(data, date(2026, 12, 7)))
        self.assertNotIn((3, 0, 3), table)
        self.assertNotIn((0, 0, 0), table)


class SiteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)
        city_file = self.out / "cadiz.json"
        city_file.write_text(json.dumps(city_data()), encoding="utf-8")
        self.paths = build_site([city_file], self.out / "site", date(2026, 12, 7))
        self.site = self.out / "site"

    def tearDown(self):
        self.tmp.cleanup()

    def page(self, path: str) -> str:
        return (self.site / path.strip("/") / "index.html").read_text(encoding="utf-8")

    def test_every_internal_link_has_a_page(self):
        for page in self.site.rglob("index.html"):
            for link in re.findall(r'href="(/[^"]*)"', page.read_text(encoding="utf-8")):
                target = self.site / link.strip("/") / "index.html" if link != "/" else self.site / "index.html"
                self.assertTrue(target.exists(), f"{page} links to {link}")

    def test_the_sitemap_lists_every_page(self):
        sitemap = (self.site / "sitemap.xml").read_text(encoding="utf-8")
        pages = {"/" + str(page.parent.relative_to(self.site)).strip(".") for page in self.site.rglob("index.html")}
        listed = {re.sub(r"/$", "", path) or "/" for path in re.findall(r"<loc>https://bus-api\.infoceanic\.es(/[^<]*)</loc>", sitemap)}
        self.assertEqual({page.rstrip("/") or "/" for page in pages}, listed)

    def test_the_line_page_opens_the_line_in_the_app(self):
        page = self.page("/cadiz/linea/m-010-cadiz-san-fernando-por-leon-herrero/")
        self.assertIn("https://bus-api.infoceanic.es/open?city=cadiz&amp;line=3", page)
        self.assertIn("utm_source%3Dweb", page)
        self.assertIn("<h2>Hacia Hospital S. Carlos</h2>", page)

    def test_lookalike_stops_get_their_direction_and_lose_the_pole_suffix(self):
        names = sorted(path for path in self.paths if "/parada/hospital-puerta-del-mar" in path)
        self.assertEqual(
            names,
            ["/cadiz/parada/hospital-puerta-del-mar-cadiz-hacia-hospital-s-carlos/", "/cadiz/parada/hospital-puerta-del-mar-cadiz-hacia-plaza-de-espana/"],
        )

    def test_a_stop_where_nobody_boards_has_no_page(self):
        self.assertNotIn("/cadiz/parada/hospital-s-carlos-san-fernando/", self.paths)


if __name__ == "__main__":
    unittest.main()
