# bus-data

Timetables, stops, line colors and route shapes for the public transport consortia of Andalucía (CTAN), one JSON file per area. The files are built every night from the CTAN unified GTFS feed (`https://api.ctan.es/v1/datos/UNIFICADO/gtfs.zip`) and served with GitHub Pages.

[`FORMAT.md`](FORMAT.md) describes the file format. The scripts use only the Python 3 standard library.

## Files

| File | Area |
|---|---|
| `cadiz.json` | Bahía de Cádiz |
| `seville.json` | Área de Sevilla |
| `granada.json` | Área de Granada |
| `malaga.json` | Área de Málaga |
| `gibraltar.json` | Campo de Gibraltar |
| `almeria.json` | Área de Almería |
| `jaen.json` | Área de Jaén |
| `cordoba.json` | Área de Córdoba |
| `huelva.json` | Costa de Huelva |

`generated-at.txt` holds the UTC time of the last build.

## Generate the files

1. Download the feed.

	```sh
	curl -fsSL -o /tmp/gtfs.zip https://api.ctan.es/v1/datos/UNIFICADO/gtfs.zip
	```

2. Run the generator with the zip and an output directory.

	```sh
	python3 -I generate.py /tmp/gtfs.zip /tmp/bus-data
	```

The generator writes the nine files and prints two tables: the size of each file, and where the town of each stop came from. It asks the CTAN API for the towns, about 1,400 requests and one minute for the nine areas, so it needs network access. With the same zip and the same CTAN answers, it gives byte-identical files. If the feed breaks an assumption, such as a missing agency or a malformed `stops.txt` line, the generator stops with an error and writes no file.

## Print the next departures at a stop

`reader.py` reads one city file and prints the town of a stop, when it has one, then the next departures at the stop for a local date and time. The stop id is the CTAN `idParada`.

```sh
python3 -I reader.py /tmp/bus-data/cadiz.json 232 2026-11-27T08:00
```

## Timetable pages

`pages.py` writes a static page for each line and each stop of the city files it gets, plus a page per city, a home page, `sitemap.xml`, and `robots.txt`. Search engines index them, and each page links to the line or stop in the app (`/open?city=…&line=…`) and to the Play listing with `utm_source=web`. The nightly build publishes the pages of Cádiz only, an experiment measured in Google Search Console (daniruizcamacho/bus#63).

```sh
python3 pages.py /tmp/site /tmp/bus-data/cadiz.json
```

A page shows the scheduled departures of each day type. The script takes the first date of each weekday in the next 28 days that is not a public holiday, and joins the weekdays with the same departures ("Lunes a jueves", "Viernes"). A trip after midnight counts on the next calendar day, as in the app. Names follow the app: prepositions in lower case, no trailing " V" on stop names, and the direction after the name when two stops of a town share it.

## Run the tests

```sh
python3 -m unittest discover -s .
```

The tests build a GTFS zip from the hand-written rows in `fixture/`.

The CI workflow (`.github/workflows/ci.yml`) runs them on every pull request.

## Holidays

`holidays.json` lists the public holidays of the Junta de Andalucía calendar (national and regional, no local ones). The generator adds them as Sunday service dates for Granada, Campo de Gibraltar, Almería, Córdoba, and Huelva, because the CTAN feed does not mark them there. Each autumn, add the next year from the decree that the Junta publishes in the BOJA, and keep the dates after the moves to Monday. The nightly log warns when the list ends within 60 days.

## Nightly build

`.github/workflows/publish.yml` runs every day at 01:30 UTC, about two hours after CTAN regenerates its feed. It also runs on manual dispatch and on every push to `main`.

1. It runs the tests and downloads the feed.
2. It generates the nine files.
3. It commits them, with `generated-at.txt` and the contents of `site/`, to the `gh-pages` branch, which GitHub Pages serves.

If a step fails, nothing is published and the previous files stay online. The commit of `generated-at.txt` each night keeps the repository active, so GitHub does not disable the scheduled workflow.

## Shared links

The bus app shares a line or a stop as a link such as `https://bus-api.infoceanic.es/open?city=cadiz&line=2`. The files in `site/` make that link work.

- `site/.well-known/assetlinks.json` lets Android open `/open` links in the app `com.infoceanic.app` without a browser.
- `site/open.html` is the page a browser shows when the app does not open the link. On Android, **Abrir en la app** opens the app if it is installed, or Google Play if it is not. **Descargar en Google Play** opens the store listing.

Android trusts `assetlinks.json` only when it holds the SHA-256 fingerprint of the key that signs the app on Google Play. To add the fingerprint, do these steps.

1. In Play Console, open the app `com.infoceanic.app`.
2. Go to **Test and release** > **Setup** > **App signing**.
3. Under **App signing key certificate**, copy the **SHA-256 certificate fingerprint**.
4. Replace `REPLACE_WITH_PLAY_APP_SIGNING_KEY_SHA256` in `site/.well-known/assetlinks.json` with it.

To open links in builds installed from EAS instead of Google Play, also add the fingerprint of the upload key. `eas credentials --platform android` prints it.

## Source

The data comes from the Consorcios de Transporte Metropolitano de Andalucía (CTAN) open data feed.
