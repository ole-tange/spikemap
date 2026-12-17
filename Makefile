# SPDX-FileCopyrightText: 2026 Ole Tange
#
# SPDX-License-Identifier: GPL-3.0-or-later

# Data pipeline for the global population spike map.
#
#   make              -> everything: spikedata.zip, web/data/ (for web/index.html) and spikemap.html (offline)
#   make -j4          -> same, 4 years at a time (needs ~4 GB RAM per job)
#   make KM=10        -> coarser and smaller; downloads are reused
#   make YEARS="2000 2025" -> selected years only (quick test)
#   make web          -> web/data/: everything the web map (web/index.html) needs
#   make standalone   -> spikemap.html: one ~21 MB file with all data, three.js and fonts inside, works offline by double-click
#   make pages        -> index.html: a copy of spikemap.html for GitHub Pages (commit it to publish)
#   make fixdata      -> applies Crimea/Perekop/coastal fill/Antarctica/NE land to an existing web/data/ in place (no sources needed)
#   make reuse        -> checks that every file states its copyright and license (https://reuse.software)
#   make clean        -> deletes build/ (generated data), keeps downloads
#   make distclean    -> also deletes downloads/
#
# Only steps whose inputs changed are re-run.

KM           ?= 5
YEARS        ?= 1975 1980 1985 1990 1995 2000 2005 2010 2015 2020 2025 2030
MINPOP       ?= 100000
PYTHON       ?= python3

DL           := downloads
BUILD        := build
DATAZIP      := spikedata.zip
SCRIPT       := make_spikedata.py

GHSL         := https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/GHS_POP_GLOBE_R2023A
NE           := https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson
NE_URL       := $(NE)/ne_10m_populated_places_simple.geojson
NE_COUNTRIES := $(NE)/ne_50m_admin_0_countries.geojson
NE_COAST     := $(NE)/ne_10m_land.geojson
NE_BORDERS   := $(NE)/ne_10m_admin_0_boundary_lines_land.geojson
CURL         := curl -fL --retry 3 --retry-delay 5 -C - --progress-bar

AGG          := $(foreach y,$(YEARS),$(BUILD)/$(KM)km/pop_$(y).npz)
CITIES       := $(BUILD)/cities_$(MINPOP).json
COUNTRIES    := $(BUILD)/$(KM)km/countries.npz

.PHONY: all clean distclean downloads web standalone pages fixdata reuse FORCE
.DELETE_ON_ERROR:

all: $(DATAZIP) web standalone

downloads: $(foreach y,$(YEARS),$(DL)/GHS_POP_E$(y)_1km.zip) $(DL)/ne_populated_places.geojson $(DL)/ne_countries.geojson $(DL)/ne_land.geojson $(DL)/ne_borders.geojson

# 1) Download (resumed if interrupted)
$(DL)/GHS_POP_E%_1km.zip:
	@mkdir -p $(DL)
	@echo "Downloading GHSL $*"
	$(CURL) -o $@.part $(GHSL)/GHS_POP_E$*_GLOBE_R2023A_54009_1000/V1-0/GHS_POP_E$*_GLOBE_R2023A_54009_1000_V1_0.zip
	@if $(PYTHON) -m zipfile -t $@.part >/dev/null 2>&1; then mv $@.part $@; \
	 else echo "ERROR: $@ is not a valid zip ($$(du -h $@.part | cut -f1)) - deleted, run make again"; \
	      rm -f $@.part; exit 1; fi

$(DL)/ne_populated_places.geojson:
	@mkdir -p $(DL)
	$(CURL) -o $@.part $(NE_URL)
	@mv $@.part $@

$(DL)/ne_countries.geojson:
	@mkdir -p $(DL)
	$(CURL) -o $@.part $(NE_COUNTRIES)
	@mv $@.part $@

# 2) Sum 1 km -> KM km (reads straight from the zip, no unpacking)
$(BUILD)/$(KM)km/pop_%.npz: $(DL)/GHS_POP_E%_1km.zip
	$(PYTHON) $(SCRIPT) aggregate $< $(KM) $@

# 3) Cities, coastline, borders
$(CITIES): $(DL)/ne_populated_places.geojson
	$(PYTHON) $(SCRIPT) cities $< $(MINPOP) $@

$(DL)/ne_land.geojson:
	@mkdir -p $(DL)
	$(CURL) -o $@.part $(NE_COAST)
	@mv $@.part $@

$(BUILD)/coast.json: $(DL)/ne_land.geojson
	$(PYTHON) $(SCRIPT) coast $< $@

$(DL)/ne_borders.geojson:
	@mkdir -p $(DL)
	$(CURL) -o $@.part $(NE_BORDERS)
	@mv $@.part $@

$(BUILD)/borders.json: $(DL)/ne_borders.geojson $(SCRIPT)
	$(PYTHON) $(SCRIPT) borders $< $@

# Countries rasterised to the same grid (uses the first year's grid as template)
$(COUNTRIES): $(DL)/ne_countries.geojson $(firstword $(AGG)) $(SCRIPT)
	$(PYTHON) $(SCRIPT) countries $< $(word 2,$^) $@

# Parameters: rewritten only when KM/YEARS/MINPOP change -> then everything is repacked
PARAM := $(BUILD)/params.txt
$(PARAM): FORCE
	@mkdir -p $(BUILD)
	@echo "KM=$(KM) YEARS=$(YEARS) MINPOP=$(MINPOP)" | cmp -s - $@ || echo "KM=$(KM) YEARS=$(YEARS) MINPOP=$(MINPOP)" > $@

# 4) Pack for the web map
$(DATAZIP): $(AGG) $(CITIES) $(COUNTRIES) $(BUILD)/coast.json $(SCRIPT) $(PARAM)
	$(PYTHON) $(SCRIPT) pack $@ $(CITIES) $(COUNTRIES) $(BUILD)/coast.json $(AGG)

FORCE:

web: web/data/data.json

web/data/data.json: $(DATAZIP) $(BUILD)/coast.json $(BUILD)/borders.json $(SCRIPT)
	rm -rf web/data
	$(PYTHON) $(SCRIPT) web $< web/data
	cp $(BUILD)/coast.json web/data/coast.json
	cp $(BUILD)/borders.json web/data/borders.json

# Old web/data/ (built before the pipeline did these fixes) when the sources are gone; idempotent
fixdata:
	$(PYTHON) $(SCRIPT) fixdata web/data

standalone: spikemap.html

THREE_URL := https://cdn.jsdelivr.net/npm/three@0.170.0/build/three.module.js

$(DL)/three.module.js:
	@mkdir -p $(DL)
	$(CURL) -o $@.part $(THREE_URL)
	@mv $@.part $@

# Fonts: the exact woff2 URLs in web/index.html's <style id="fonts"> (Fontsource on jsDelivr, pinned), saved under their path
FONT_CDN := https://cdn.jsdelivr.net/npm/@fontsource/
FONTS   := $(patsubst $(FONT_CDN)%,$(DL)/fonts/%,$(shell grep -o '$(FONT_CDN)[-a-z0-9@./]*\.woff2' web/index.html))

$(DL)/fonts/%.woff2:
	@mkdir -p $(@D)
	$(CURL) -o $@.part $(FONT_CDN)$*.woff2
	@mv $@.part $@

spikemap.html: web/data/data.json web/index.html $(DL)/three.module.js $(FONTS) $(SCRIPT)
	$(PYTHON) $(SCRIPT) standalone web $(DL)/three.module.js $(DL)/fonts $@

# License check: REUSE (pip install reuse)
REUSE        ?= reuse
reuse:
	$(REUSE) lint

# GitHub Pages serves the repository root: index.html is the offline single file
pages: index.html

index.html: spikemap.html
	cp $< $@

clean:
	rm -rf $(BUILD) $(DATAZIP) web/data spikemap.html

distclean: clean
	rm -rf $(DL)
