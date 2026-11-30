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

The generator writes the nine files and prints a table with the size of each one. The same zip always gives byte-identical files. If the feed breaks an assumption, such as a missing agency or a malformed `stops.txt` line, the generator stops with an error and writes no file.

## Print the next departures at a stop

`reader.py` reads one city file and prints the next departures at a stop for a local date and time. The stop id is the CTAN `idParada`.

```sh
python3 -I reader.py /tmp/bus-data/cadiz.json 232 2026-11-27T08:00
```

## Run the tests

```sh
python3 -m unittest discover -s .
```

The tests build a GTFS zip from the hand-written rows in `fixture/`.

## Nightly build

`.github/workflows/publish.yml` runs every day at 01:30 UTC, about two hours after CTAN regenerates its feed. It also runs on manual dispatch and on every push to `main`.

1. It runs the tests and downloads the feed.
2. It generates the nine files.
3. It commits them, with `generated-at.txt`, to the `gh-pages` branch, which GitHub Pages serves.

If a step fails, nothing is published and the previous files stay online. The commit of `generated-at.txt` each night keeps the repository active, so GitHub does not disable the scheduled workflow.

## Source

The data comes from the Consorcios de Transporte Metropolitano de Andalucía (CTAN) open data feed.
