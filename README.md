<!--
SPDX-FileCopyrightText: 2026 Ole Tange

SPDX-License-Identifier: GPL-3.0-or-later
-->

# World population in 3D – spike map

**Live:** <https://ole-tange.github.io/spikemap/>

An interactive 3D population spike map of the whole world. It runs in the browser as a single page (three.js, WebGL2). Every 5 km cell is raised by its population and coloured from green to red. You can show it as a globe or a flat map, move a year slider from 1975 to 2030 (or press **Play**), and click a country to highlight it. The panel also has a **Height** slider, a **Smoothing** slider (Gaussian, in 5 km cells; 0 = raw cells), a **Rayshader style** button that switches to a look inspired by rayshader maps, and a **Selected country only** checkbox.

## What is in here

| File | Purpose |
|---|---|
| `Makefile` | Downloads the source data and builds everything, re-running only the steps whose inputs changed |
| `make_spikedata.py` | The pipeline steps the Makefile calls |
| `web/index.html` | The map page. It reads its data from `web/data/` |
| `index.html` | The GitHub Pages site: a copy of the offline `spikemap.html` (`make pages`) |
| `LICENSES/`, `COPYING` | The license text (GPL-3.0-or-later) |

## Requirements

- Python 3 with `numpy`, `pillow` and `rasterio`. A virtual environment avoids the "externally-managed-environment" error:
  `python3 -m venv .venv && . .venv/bin/activate && pip install numpy pillow rasterio`
- `curl` and `make`
- About 4 GB of disk for the downloads and about 4 GB of RAM per parallel job

## Download

The [releases](https://github.com/ole-tange/spikemap/releases) have `spikemap.html`, the whole map in one file that opens by double-click and works offline, and `spikedata.zip`, the packed population data. With `spikedata.zip` in the top folder, `make -o spikedata.zip web standalone` builds the web data and the offline file without the 3 GB GHSL download.

## Build

```sh
make              # downloads (~3 GB), builds web/data/ and the offline spikemap.html
```

Options:

- `make -j4 web` runs four years in parallel.
- `make KM=10 web` gives coarser, smaller data.
- `make YEARS="2000 2025" web` builds only the years you list, which makes a quick test.
- `make spikemap.html` (or `make standalone`) builds only the offline file.
- `make fixdata` (or `python3 make_spikedata.py fixdata web/data`) post-processes an existing `web/data/` in place without the sources: Crimea to Ukraine, drops the Perekop line, fills coastal cells with the nearest country, adds Antarctica and adds Natural Earth land to the land mask. It also renames data built with the old Danish file and key names (`byer`, `lande`, `kyst`, `graenser`, …) to the English ones the page now reads. It is safe to run more than once. Data built before these fixes moved into the pipeline needs either `make web` or `make fixdata`, because the page no longer does them itself.
- `make pages` copies `spikemap.html` to `index.html`, which GitHub Pages serves from the repository root. Commit it to update the site.
- `make reuse` checks with [REUSE](https://reuse.software) that every file states its copyright and license (needs `pip install reuse`).
- `make clean` deletes the generated data but keeps the downloads.

## View

Either serve the folder over HTTP (the page reads its data with `fetch`, which browsers block for pages opened from disk):

```sh
cd web && python3 -m http.server 8000     # open http://localhost:8000
```

or build a single file that opens by double-click:

```sh
make standalone   # -> spikemap.html (~21 MB, all data, three.js and the fonts inside: works offline, no network requests)
```

The web page loads three.js and the fonts (Fontsource) from jsDelivr; there are no Google Fonts. For the offline file, the build downloads three.js and the fonts into `downloads/` (`downloads/fonts/`).

To publish it, upload `web/index.html` together with everything in `web/data/` (`data.json`, the `*.txt` files, `coast.json`, `borders.json`), keeping the `data/` folder.

### Start view

The default start is a view over Northern Europe. Open the page with `?start=russia` for the Russia view, or change `START` / `START_VIEWS` at the top of the module script. `START_VIEWS` also holds the load-screen picture's geometry (`img`). To replace the load-screen picture, put the new image as a base64 JPEG in the `#load` CSS rule, and set `START_VIEWS.<view>.img` to the window size (CSS px) it was taken in (`win`) and its pixel size (`px`).

## Controls

| Action | Keys and mouse |
|---|---|
| Zoom | `+` / `−`, or the mouse wheel (`Ctrl`/`Cmd` with `+` / `−` / `0` is left to the browser's own zoom) |
| Move | Arrow keys, or drag |
| Move the view | `W`/`A`/`S`/`D` shift the picture on screen |
| Rotate and tilt | `Ctrl` + arrow keys, `Q`/`E`, `PgUp`/`PgDn`, or right-drag |
| Touch | One finger pans; two fingers pinch to zoom, twist to rotate, and move up/down to tilt |
| Other keys | `N` or the compass button turns north up, `G` switches globe/flat, `H` hides the panels |
| Countries | Click a country to select it, `Ctrl`/`Cmd`+click to add or remove one (multi-select), `Esc` to deselect |
| About | The **About** button shows the version, the data sources and the licenses |
| Debug | Double-click the compass to show the **Debug** button. It shows the view parameters (lon, lat, az, d, tilt, shift, …) and start-up timings |

## Data and notes

- **Population:** GHSL GHS-POP R2023A, European Commission JRC (CC BY 4.0), 1 km Mollweide.
- **Cities, countries, coastline and borders:** Natural Earth (public domain).
- **Crimea:** Natural Earth's default country file draws Crimea as Russian. The pipeline reassigns it to Ukraine and drops the Perekop line as a border.

## License

Copyright 2026 Ole Tange.

The code (`Makefile`, `make_spikedata.py`, `web/index.html`) is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version. See `COPYING`.

The data the build produces is not covered by that license: the population data is GHSL GHS-POP R2023A by the European Commission JRC under CC BY 4.0, and the cities, countries, coastline and borders come from Natural Earth (public domain). The page loads three.js (MIT) and the Red Hat Display, Red Hat Text and Antonio fonts (SIL OFL 1.1), and `spikemap.html` contains copies of them.
