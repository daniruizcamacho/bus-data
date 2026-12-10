import argparse
import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from reader import MINUTES_PER_DAY, date_key, runs_on

SITE_URL = "https://bus-api.infoceanic.es"
APP_NAME = "Horarios Interurbano Andalucía"
APP_PACKAGE = "com.infoceanic.app"
CITY_NAMES = {
    "cadiz": "Bahía de Cádiz",
    "seville": "Área de Sevilla",
    "granada": "Área de Granada",
    "malaga": "Área de Málaga",
    "gibraltar": "Campo de Gibraltar",
    "almeria": "Área de Almería",
    "jaen": "Área de Jaén",
    "cordoba": "Área de Córdoba",
    "huelva": "Costa de Huelva",
}
WEEKDAY_NAMES = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábados", "domingos")
SUNDAY = 6
SAMPLE_WINDOW_DAYS = 28
CONNECTORS = frozenset({"de", "del", "al", "a", "y", "en", "por", "con", "sin", "entre", "para"})
ARTICLES = frozenset({"el", "la", "los", "las"})
SEGMENT_STARTS = "-/("
POLE_SUFFIX = re.compile(r"\s+V$")
LINE_CODE = re.compile(r"^((?:[A-Z]{1,2}|[A-Z][0-9])-[0-9]{1,4}[A-Z]?)\s+(.*)$")


class Line(NamedTuple):
    index: int
    id: str
    code: str
    name: str
    color: str
    text_color: str
    path: str


class Stop(NamedTuple):
    index: int
    id: str
    name: str
    hint: str
    lat: float
    lon: float
    town: str
    path: str


class Timetable(NamedTuple):
    label: str
    times: list[int]


def format_place_name(name: str) -> str:
    if name.isupper():
        name = name.title()
    tokens = re.split(r"(\s+|[-/()])", name)
    words = [index for index, token in enumerate(tokens) if token and not token.isspace() and token not in "-/()"]
    result = list(tokens)
    for position, index in enumerate(words):
        lower = tokens[index].lower()
        previous = tokens[words[position - 1]].lower() if position > 0 else None
        starts_segment = position == 0 or any(tokens[between] in SEGMENT_STARTS for between in range(words[position - 1] + 1, index) if tokens[between])
        ends_segment = position == len(words) - 1 or any(tokens[between] in "-/)" for between in range(index + 1, words[position + 1]) if tokens[between])
        if starts_segment or ends_segment:
            continue
        if lower in CONNECTORS or (lower in ARTICLES and previous in CONNECTORS):
            result[index] = lower
    return "".join(result)


def label_line(code: str, name: str) -> tuple[str, str]:
    match = LINE_CODE.match(name)
    return (match.group(1), match.group(2)) if match else (code, name)


def relative_luminance(color: str) -> float:
    channels = [int(color[position:position + 2], 16) / 255 for position in (1, 3, 5)]
    red, green, blue = [channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4 for channel in channels]
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def readable_text_on(color: str) -> str:
    luminance = relative_luminance(color)
    return "#FFFFFF" if 1.05 / (luminance + 0.05) >= (luminance + 0.05) / 0.05 else "#000000"


def slugify(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


def holidays_of(data: dict) -> set[int]:
    return {
        added
        for weekdays, _, _, added_dates, _ in data["services"]
        if weekdays[SUNDAY] == "1"
        for added in added_dates
        if date(added // 10000, added // 100 % 100, added % 100).weekday() != SUNDAY
    }


def sample_week(data: dict, today: date) -> list[date]:
    holidays = holidays_of(data)
    days = [today + timedelta(days=offset) for offset in range(SAMPLE_WINDOW_DAYS)]
    return [
        next((day for day in days if day.weekday() == weekday and date_key(day) not in holidays), today + timedelta(days=(weekday - today.weekday()) % 7))
        for weekday in range(7)
    ]


def departures_by_day(data: dict, week: list[date]) -> dict[tuple[int, int, int], list[list[int]]]:
    running = {}
    for day in {neighbour for day in week for neighbour in (day, day - timedelta(days=1))}:
        running[day] = {index for index, service in enumerate(data["services"]) if runs_on(service, day)}
    table: dict[tuple[int, int, int], list[list[int]]] = defaultdict(lambda: [[] for _ in week])
    for column, day in enumerate(week):
        for previous_day, shift in ((day - timedelta(days=1), MINUTES_PER_DAY), (day, 0)):
            active = running[previous_day]
            for pattern_index, service, start in data["trips"]:
                if service not in active:
                    continue
                route, _, _, stops, offsets, arrival_only = data["patterns"][pattern_index]
                for position, stop in enumerate(stops):
                    minute = start + offsets[position] - shift
                    if position in arrival_only or not 0 <= minute < MINUTES_PER_DAY:
                        continue
                    table[(stop, route, stops[-1])][column].append(minute)
    for columns in table.values():
        for times in columns:
            times.sort()
    return table


def day_label(first: int, last: int) -> str:
    if first == 0 and last == SUNDAY:
        return "Todos los días"
    names = [WEEKDAY_NAMES[day] + (" y festivos" if day == SUNDAY else "") for day in (first, last)]
    label = names[0] if first == last else f"{WEEKDAY_NAMES[first]} a {names[1]}"
    if first == SUNDAY - 1 and last == SUNDAY:
        label = "sábados, domingos y festivos"
    return label[0].upper() + label[1:]


def group_days(columns: list[list[int]]) -> list[Timetable]:
    groups = []
    first = 0
    for day in range(1, len(columns) + 1):
        if day == len(columns) or columns[day] != columns[first]:
            groups.append(Timetable(day_label(first, day - 1), columns[first]))
            first = day
    return groups


def clock(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def build_model(data: dict, table: dict) -> tuple[list[Line], list[Stop]]:
    city = data["city"]
    lines = []
    used_paths = set()
    for index, (route_id, short_name, long_name, color, _) in enumerate(data["routes"]):
        code, name = label_line(short_name, long_name)
        name = format_place_name(name)
        path = unique_path(f"/{city}/linea/{slugify(f'{code} {name}')}/", route_id, used_paths)
        background = color or "#0B3D2A"
        lines.append(Line(index, route_id, code, name, background, readable_text_on(background), path))
    towns = data.get("towns", [])
    rows = []
    for row in data["stops"]:
        town_index = row[4] if len(row) > 4 else None
        town = format_place_name(towns[town_index][1]) if town_index is not None else ""
        rows.append((row[0], POLE_SUFFIX.sub("", format_place_name(row[1])), row[2], row[3], town))
    served = {stop for (stop, _, _) in table}
    lookalikes = Counter((name, town) for index, (_, name, _, _, town) in enumerate(rows) if index in served)
    hints = {index: f"hacia {rows[main_destination(table, index)][1]}" for index, row in enumerate(rows) if index in served and lookalikes[(row[1], row[4])] > 1}
    same_hint = Counter((rows[index][1], rows[index][4], hint) for index, hint in hints.items())
    stops = []
    for index, (stop_id, name, lat, lon, town) in enumerate(rows):
        hint = hints.get(index, "")
        if hint and same_hint[(name, town, hint)] > 1:
            hint = f"{hint}, parada {stop_id}"
        path = unique_path(f"/{city}/parada/{slugify(f'{name} {town} {hint}')}/", stop_id, used_paths)
        stops.append(Stop(index, stop_id, name, hint, lat, lon, town, path))
    return lines, stops


def main_destination(table: dict, stop: int) -> int:
    counts = Counter()
    for (stop_index, _, destination), columns in table.items():
        if stop_index == stop:
            counts[destination] += sum(len(times) for times in columns)
    return counts.most_common(1)[0][0]


def unique_path(path: str, item_id: str, used: set[str]) -> str:
    if path in used:
        path = f"{path[:-1]}-{slugify(item_id)}/"
    used.add(path)
    return path


def app_link(city: str, kind: str, item_id: str) -> str:
    return f"{SITE_URL}/open?{urlencode({'city': city, kind: item_id})}"


def store_link(city: str, kind: str, item_id: str) -> str:
    referrer = urlencode({"utm_source": "web", "utm_medium": "seo", "city": city, kind: item_id})
    return f"https://play.google.com/store/apps/details?id={APP_PACKAGE}&referrer={quote(referrer)}"


STYLE = """
:root { color-scheme: light; --green: #0B3D2A; --mint: #CFE8D8; --albero: #D9A441; --text: #1B2A22; --muted: #4A5A51; --line: #D5E2DA; }
* { box-sizing: border-box; }
body { margin: 0; font-family: system-ui, sans-serif; line-height: 1.5; color: var(--text); background: #F5F8F6; }
header { background: var(--mint); padding: 1rem; }
header a { color: var(--green); font-weight: 700; text-decoration: none; }
main { max-width: 48rem; margin: 0 auto; padding: 1rem; }
h1 { font-size: 1.6rem; line-height: 1.25; margin: 0.5rem 0; }
h2 { font-size: 1.25rem; margin: 2rem 0 0.5rem; }
h3 { font-size: 1rem; margin: 1rem 0 0.25rem; }
a { color: var(--green); }
.badge { display: inline-block; white-space: nowrap; min-width: 3.5rem; padding: 0.1rem 0.5rem; border-radius: 0.4rem; font-weight: 700; text-align: center; text-decoration: none; }
.code { white-space: nowrap; }
.lead { color: var(--muted); }
.cta { display: flex; flex-wrap: wrap; gap: 0.75rem; margin: 1rem 0; }
.button { display: inline-block; padding: 0.7rem 1.2rem; border-radius: 999px; border: 2px solid var(--green); font-weight: 600; text-decoration: none; }
.button.primary { background: var(--green); color: #FFFFFF; }
.times { display: flex; flex-wrap: wrap; gap: 0.35rem; list-style: none; padding: 0; margin: 0; }
.times li { padding: 0.15rem 0.45rem; border: 1px solid var(--line); border-radius: 0.35rem; background: #FFFFFF; font-variant-numeric: tabular-nums; }
.list { list-style: none; padding: 0; margin: 0; background: #FFFFFF; border: 1px solid var(--line); border-radius: 0.75rem; }
.list li { padding: 0.6rem 0.8rem; border-top: 1px solid var(--line); }
.list li:first-child { border-top: 0; }
.note { font-size: 0.875rem; color: var(--muted); margin-top: 2.5rem; }
"""


def page(title: str, description: str, path: str, body: str, extra_head: str = "") -> str:
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<meta name="description" content="{escape(description)}">
<link rel="canonical" href="{SITE_URL}{path}">
<meta property="og:type" content="website">
<meta property="og:locale" content="es_ES">
<meta property="og:title" content="{escape(title)}">
<meta property="og:description" content="{escape(description)}">
{extra_head}<style>{STYLE}</style>
</head>
<body>
<header><a href="/">{escape(APP_NAME)}</a></header>
<main>
{body}
<p class="note">{escape(APP_NAME)} es una app independiente. No es la app oficial de la Junta de Andalucía, de la Red de Consorcios de Transporte de Andalucía (CTAN) ni de ningún consorcio. Los horarios son los programados en los datos abiertos de CTAN y pueden cambiar por el tráfico o por incidencias. Para decisiones importantes, consulta al consorcio o al operador de la línea.</p>
</main>
</body>
</html>
"""


def badge(line: Line) -> str:
    return f'<span class="badge" style="background:{escape(line.color)};color:{escape(line.text_color)}">{escape(line.code)}</span>'


def cta(city: str, kind: str, item_id: str) -> str:
    return (
        '<div class="cta">'
        f'<a class="button primary" href="{escape(app_link(city, kind, item_id))}">Ver las próximas salidas en la app</a>'
        f'<a class="button" href="{escape(store_link(city, kind, item_id))}">Descargar gratis en Google Play</a>'
        "</div>"
    )


def timetable_html(columns: list[list[int]]) -> str:
    parts = []
    for timetable in group_days(columns):
        parts.append(f"<h3>{escape(timetable.label)}</h3>")
        if timetable.times:
            parts.append('<ul class="times">' + "".join(f"<li>{clock(minute)}</li>" for minute in timetable.times) + "</ul>")
        else:
            parts.append("<p>Sin servicio.</p>")
    return "".join(parts)


def updated_note(updated: date) -> str:
    return f'<p class="lead">Horario previsto, actualizado el {updated.day} de {MONTHS[updated.month - 1]} de {updated.year}.</p>'


MONTHS = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")


def stop_link(stop: Stop, served_stops: set[int]) -> str:
    return f'<a href="{stop.path}">{escape(stop.name)}</a>' if stop.index in served_stops else escape(stop.name)


def line_page(data: dict, line: Line, stops: list[Stop], table: dict, served_stops: set[int], today: date) -> str:
    city = data["city"]
    trips_per_pattern = Counter(trip[0] for trip in data["trips"])
    by_direction: dict[int, list[int]] = defaultdict(list)
    for index, pattern in enumerate(data["patterns"]):
        if pattern[0] == line.index and trips_per_pattern[index]:
            by_direction[pattern[1] or 0].append(index)
    sections = []
    for direction in sorted(by_direction):
        main_pattern = data["patterns"][max(by_direction[direction], key=lambda index: trips_per_pattern[index])]
        pattern_stops = main_pattern[3]
        origin, destination = stops[pattern_stops[0]], stops[pattern_stops[-1]]
        columns = table.get((origin.index, line.index, destination.index), [[] for _ in range(7)])
        stop_items = "".join(f"<li>{stop_link(stop, served_stops)}{escape(f' · {stop.town}' if stop.town else '')}</li>" for stop in (stops[index] for index in pattern_stops))
        sections.append(
            f"<h2>Hacia {escape(destination.name)}</h2>"
            f"<p>Salidas desde {escape(origin.name)}:</p>{timetable_html(columns)}"
            f"<h3>Paradas</h3><ol class=\"list\">{stop_items}</ol>"
        )
    title = f"{line.code} {line.name}: horario y paradas"
    description = f"Horario de la línea {line.code} {line.name} ({CITY_NAMES.get(city, city)}): salidas de lunes a domingo y todas sus paradas."
    body = (
        f'<p><a href="/{city}/">{escape(CITY_NAMES.get(city, city))}</a></p>'
        f"<h1>{badge(line)} {escape(line.name)}</h1>{updated_note(today)}{cta(city, 'line', line.id)}"
        + "".join(sections)
    )
    return page(title, description, line.path, body)


def stop_page(data: dict, stop: Stop, lines: list[Line], stops: list[Stop], table: dict, today: date) -> str:
    city = data["city"]
    sections = []
    served = sorted(
        ((route, destination) for (stop_index, route, destination) in table if stop_index == stop.index),
        key=lambda key: (lines[key[0]].code, stops[key[1]].name),
    )
    for route, destination in served:
        line = lines[route]
        sections.append(
            f'<h2><a href="{line.path}">{badge(line)}</a> hacia {escape(stops[destination].name)}</h2>'
            f"{timetable_html(table[(stop.index, route, destination)])}"
        )
    place = f"{stop.name} ({stop.town})" if stop.town else stop.name
    if stop.hint:
        place = f"{place}, {stop.hint}"
    codes = list(dict.fromkeys(lines[route].code for route, _ in served))
    title = f"Parada {place}: horarios de autobús"
    description = f"Horarios de las líneas {', '.join(codes)} en la parada {place}, {CITY_NAMES.get(city, city)}."
    structured = {
        "@context": "https://schema.org",
        "@type": "BusStop",
        "name": stop.name,
        "url": f"{SITE_URL}{stop.path}",
    }
    if stop.lat is not None and stop.lon is not None:
        structured["geo"] = {"@type": "GeoCoordinates", "latitude": stop.lat, "longitude": stop.lon}
    head = f'<script type="application/ld+json">{json.dumps(structured, ensure_ascii=False)}</script>\n'
    body = (
        f'<p><a href="/{city}/">{escape(CITY_NAMES.get(city, city))}</a></p>'
        f"<h1>Parada {escape(place)}</h1>{updated_note(today)}"
        f"<p>Líneas: {', '.join(f'<span class=\"code\">{escape(code)}</span>' for code in codes)}.</p>{cta(city, 'stop', stop.id)}"
        + "".join(sections)
    )
    return page(title, description, stop.path, body, head)


def city_page(data: dict, lines: list[Line], stops: list[Stop], served_stops: set[int]) -> str:
    city = data["city"]
    name = CITY_NAMES.get(city, city)
    line_items = "".join(f'<li><a href="{line.path}">{badge(line)} {escape(line.name)}</a></li>' for line in sorted(lines, key=lambda line: (line.code, line.name)))
    by_town: dict[str, list[Stop]] = defaultdict(list)
    for stop in stops:
        if stop.index in served_stops:
            by_town[stop.town or "Otras paradas"].append(stop)
    town_sections = "".join(
        f"<h3>{escape(town)}</h3><ul class=\"list\">"
        + "".join(f'<li><a href="{stop.path}">{escape(stop.name)}</a>{escape(f" · {stop.hint}" if stop.hint else "")}</li>' for stop in sorted(by_town[town], key=lambda stop: (stop.name, stop.hint)))
        + "</ul>"
        for town in sorted(by_town)
    )
    body = (
        f"<h1>Horarios de autobús interurbano: {escape(name)}</h1>"
        f'<p class="lead">Todas las líneas y paradas del consorcio de transporte de {escape(name)}, con sus horarios.</p>'
        f"<h2>Líneas</h2><ul class=\"list\">{line_items}</ul>"
        f"<h2>Paradas por municipio</h2>{town_sections}"
    )
    return page(f"Horarios de autobús interurbano en {name}", f"Horarios y paradas de las {len(lines)} líneas interurbanas de {name}.", f"/{city}/", body)


def home_page(cities: list[str]) -> str:
    items = "".join(f'<li><a href="/{city}/">{escape(CITY_NAMES.get(city, city))}</a></li>' for city in cities)
    body = (
        "<h1>Horarios de autobús interurbano en Andalucía</h1>"
        '<p class="lead">Horarios y paradas de las líneas de los consorcios de transporte de Andalucía.</p>'
        f'<ul class="list">{items}</ul>'
        '<div class="cta">'
        f'<a class="button primary" href="https://play.google.com/store/apps/details?id={APP_PACKAGE}&amp;referrer={quote(urlencode({"utm_source": "web", "utm_medium": "seo"}))}">Descargar la app gratis en Google Play</a>'
        "</div>"
    )
    return page(f"{APP_NAME}: horarios de autobús, tren y barco", "Horarios y paradas del transporte interurbano de Andalucía.", "/", body)


def write(out: Path, path: str, html: str) -> None:
    target = out / path.strip("/") / "index.html" if path != "/" else out / "index.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(html, encoding="utf-8")


def build_site(city_files: list[Path], out: Path, today: date) -> list[str]:
    paths = ["/"]
    cities = []
    for city_file in city_files:
        data = json.loads(city_file.read_bytes())
        table = departures_by_day(data, sample_week(data, today))
        lines, stops = build_model(data, table)
        served_lines = {route for (_, route, _) in table}
        served_stops = {stop for (stop, _, _) in table}
        lines = [line for line in lines if line.index in served_lines]
        by_index = {line.index: line for line in lines}
        for line in lines:
            write(out, line.path, line_page(data, line, stops, table, served_stops, today))
        for stop in stops:
            if stop.index in served_stops:
                write(out, stop.path, stop_page(data, stop, by_index, stops, table, today))
        write(out, f"/{data['city']}/", city_page(data, lines, stops, served_stops))
        cities.append(data["city"])
        paths += [f"/{data['city']}/"] + [line.path for line in lines] + [stops[index].path for index in sorted(served_stops)]
    write(out, "/", home_page(cities))
    sitemap = "".join(f"<url><loc>{SITE_URL}{path}</loc><lastmod>{today.isoformat()}</lastmod></url>" for path in paths)
    (out / "sitemap.xml").write_text(f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{sitemap}</urlset>\n', encoding="utf-8")
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITE_URL}/sitemap.xml\n", encoding="utf-8")
    return paths


def main() -> None:
    parser = argparse.ArgumentParser(description="Write static timetable pages for each line and stop of bus-data city files.")
    parser.add_argument("out", type=Path)
    parser.add_argument("city_json", type=Path, nargs="+")
    parser.add_argument("--today", type=date.fromisoformat, default=datetime.now(ZoneInfo("Europe/Madrid")).date())
    args = parser.parse_args()
    paths = build_site(args.city_json, args.out, args.today)
    print(f"Wrote {len(paths)} pages")


if __name__ == "__main__":
    main()
