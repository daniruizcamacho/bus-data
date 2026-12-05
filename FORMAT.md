# bus-data file format

This page describes version 1. The generator writes one file per city, named `<city>.json`, where `<city>` is an `APP_ENV` value from `app.config.js`. Each file is compact UTF-8 JSON, with no spaces or line breaks between tokens.

## Top-level keys

| Key | Type | Content |
|---|---|---|
| `version` | number | The schema version, `1`. |
| `city` | string | The `APP_ENV` city id, for example `cadiz`. |
| `agency` | string | The GTFS `agency_id`, for example `CMTBC`. |
| `timezone` | string | The agency time zone. Every city uses `Europe/Madrid`. |
| `routes` | array | One row per line of the agency. |
| `stops` | array | One row per stop that at least one trip serves. |
| `towns` | array | One row per town (CTAN `nucleo`) that at least one stop belongs to. |
| `services` | array | One row per service calendar. |
| `patterns` | array | One row per distinct stop sequence and running time. |
| `trips` | array | One row per trip. |
| `shapes` | array | One encoded polyline per distinct route shape. |

Each row is an array, not an object, to keep the files small. A row points at a row of another table by its zero-based index in that table.

## Ids match the CTAN API

The `id` of a route or a stop is the GTFS id without the consortium prefix. GTFS route `2_3` becomes `"3"`, the `idLinea` that `/Consorcios/2/lineas` returns for M-011. GTFS stop `2_232` becomes `"232"`, the `idParada` of Plaza De España.

## Rows

### `routes`

`[id, shortName, longName, color, textColor]`

- `shortName` and `longName` are the GTFS `route_short_name` and `route_long_name`, unchanged.
- `color` and `textColor` are `"#RRGGBB"` in upper case. Each one is `null` when the feed has no valid color.

### `stops`

`[id, name, lat, lon, town]`

- `lat` and `lon` are degrees rounded to 5 decimals, about 1 m. Both are `null` when the feed has no coordinates for the stop.
- `town` is an index in `towns`, or `null` when no town is known for the stop (see [Towns](#towns)).

### `towns`

`[id, name, municipality, zone]`

- `id` is the CTAN `idNucleo`, `name` is the `nucleo`, and `zone` is the `idZona`, for example `"A"`.
- `municipality` is the CTAN `municipio` that the town belongs to. A town named after its municipality has the same text in both fields.
- The text is as CTAN publishes it: some areas, such as Huelva, write it in capitals.
- The rows are sorted by `id`, first by length and then as text.

### `services`

`[weekdays, startDate, endDate, addedDates, removedDates]`

- `weekdays` has 7 characters, Monday first. A `"1"` means that the service runs on that weekday, so `"1111100"` is Monday to Friday.
- `startDate` and `endDate` are the first and the last date of the calendar, as `YYYYMMDD` numbers such as `20261208`.
- `addedDates` and `removedDates` are the sorted `YYYYMMDD` dates from `calendar_dates.txt`. For Granada, Campo de Gibraltar, Almería, Córdoba, and Huelva, `addedDates` also holds the regional public holidays (see [Public holidays](#public-holidays)).
- A service that exists only in `calendar_dates.txt` has `weekdays` `"0000000"`, and `null` for both `startDate` and `endDate`.

To decide whether a service runs on a date, apply these rules in order:

1. If the date is in `removedDates`, the service does not run.
2. If the date is in `addedDates`, the service runs.
3. In all other cases, the service runs when its `weekdays` flag for that date is `"1"` and the date is between `startDate` and `endDate`, both included.

### `patterns`

`[route, directionId, shape, stops, offsets, arrivalOnly]`

- `route` is an index in `routes`.
- `directionId` is the GTFS `direction_id`, `0` or `1`, or `null`.
- `shape` is an index in `shapes`, or `null` when the feed has no shape for these trips.
- `stops` holds indexes in `stops`, in travel order. The last entry is the destination.
- `offsets` holds the minutes from the first stop to each stop. It has the same length as `stops`, and its first value is `0`.
- `arrivalOnly` holds the positions in this pattern's `stops` array where nobody can board. It always holds the last position. It also holds every stop that GTFS marks with `pickup_type` 1.

### `trips`

`[pattern, service, start]`

- `pattern` is an index in `patterns`, and `service` is an index in `services`.
- `start` is the departure time from the first stop, in minutes since the start of the service day. A value of 1440 or more is after midnight, so `1450` is 00:10 on the next calendar date.

The rows are sorted by `pattern`, then by `start`.

### `shapes`

Each entry is a [Google encoded polyline](https://developers.google.com/maps/documentation/utilities/polylinealgorithm) with 5 decimals of precision. The generator simplifies each GTFS shape with the Douglas-Peucker algorithm and a 5 m tolerance before it encodes the shape. Identical shapes appear once.

## Towns

The GTFS feed has no town for a stop, so the generator asks CTAN. It takes the town of each stop from the first source that answers.

1. `/Consorcios/<id>/paradas`, the list of the stops that CTAN publishes. It leaves out 0 to 48 % of the stops that trips serve, depending on the area, often the stop on the opposite side of the street.
2. `/Consorcios/<id>/paradas/<stopId>`, the detail of one stop. CTAN answers it for almost every stop that the list leaves out.
3. The town of the nearest stop from source 1 within 300 m. The generator uses it when CTAN fails or does not know the stop.
4. `null`, when no source gives a town.

A town with no municipality, or with the placeholder zone `--`, does not count, and the stop goes to the next source. The generator stops without writing a file when the list of source 1 fails. It warns on stderr when a request of source 2 fails, and stops asking after 45 s for each area, so a slow CTAN API cannot hold back the nightly build.

The files with towns keep `version` `1`. A reader that ignores the `towns` key and the fifth column of `stops` reads them as before. A reader of the `towns` rows must treat a file without `towns`, and a stop row with four columns, as a file where no town is known, because a cached file from before this change can still be in use.

## Departures cross midnight

A trip departs from position `i` of its pattern at `start + offsets[i]` minutes after the start of its service day, unless `i` is in `arrivalOnly`. For a service that runs on date D, minutes past 1440 fall on date D + 1. The departures on date D therefore include trips of the services that run on D - 1. `next_departures` in `reader.py` is the reference implementation. It reads the services of D - 1, D, and D + 1.

## Public holidays

A public holiday is a date that `addedDates` gives to a service that runs on Sundays, on a day when the service does not run by its `weekdays`. A service that does not run on Sundays does not run on a holiday.

The CTAN feed marks the holidays of Cádiz, Sevilla, Málaga, and Jaén this way. It marks none, or only a few, for Granada, Campo de Gibraltar, Almería, Córdoba, and Huelva, although their timetables run the Sunday service on holidays. For those five areas the generator adds each date of `holidays.json` to every service that runs on Sundays, when the date falls inside the service period, the service does not already run that weekday, and the feed does not remove it from that service. `holidays.json` holds the national and regional holidays of the Junta de Andalucía calendar, after the moves to Monday. It has no local holidays. The generator prints a warning when the last date is less than 60 days away.

`reader.py` does not apply the rule that a service without Sundays stays off on a holiday.

## Limits

- GTFS counts service-day minutes from 12 hours before noon. On the two days a year when the clocks change, departures before 03:00 can be one hour off.
- The files apply `calendar.txt` and `calendar_dates.txt` as the feed has them, plus the holidays of `holidays.json` for the five areas listed in [Public holidays](#public-holidays). CTAN marks the public holidays of Cádiz, Sevilla, Málaga, and Jaén in the feed, and the generator adds none to those four.
