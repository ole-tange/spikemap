# Data pipeline for the global population spike map.
#
#   make              -> everything: spikedata.zip, web/data/ (for web/index.html) and spikemap.html (offline)
#   make -j4          -> same, 4 years at a time (needs ~4 GB RAM per job)
#   make KM=10        -> coarser and smaller; downloads are reused
#   make AAR="2000 2025"   -> selected years only (quick test)
#   make web          -> web/data/: everything the web map (web/index.html) needs
#   make standalone   -> spikemap.html: one ~21 MB file with all data, three.js and fonts inside, works offline by double-click
#   make fixdata      -> applies Crimea/Perekop/coastal fill/Antarctica/NE land to an existing web/data/ in place (no sources needed)
#   make clean        -> deletes build/ (generated data), keeps downloads
#   make distclean    -> also deletes downloads/
#
# Only steps whose inputs changed are re-run.

KM      ?= 5
AAR     ?= 1975 1980 1985 1990 1995 2000 2005 2010 2015 2020 2025 2030
MINPOP  ?= 100000
PYTHON  ?= python3

DL      := downloads
BUILD   := build
UD      := spikedata.zip
SCRIPT  := make_spikedata.py

GHSL    := https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/GHS_POP_GLOBE_R2023A
NE      := https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson
NE_URL  := $(NE)/ne_10m_populated_places_simple.geojson
NE_LAND := $(NE)/ne_50m_admin_0_countries.geojson
NE_KYST := $(NE)/ne_10m_land.geojson
NE_GR   := $(NE)/ne_10m_admin_0_boundary_lines_land.geojson
CURL    := curl -fL --retry 3 --retry-delay 5 -C - --progress-bar

AGG     := $(foreach y,$(AAR),$(BUILD)/$(KM)km/pop_$(y).npz)
BYER    := $(BUILD)/byer_$(MINPOP).json
LANDE   := $(BUILD)/$(KM)km/lande.npz

.PHONY: all clean distclean downloads web standalone fixdata FORCE
.DELETE_ON_ERROR:

all: $(UD) web standalone

downloads: $(foreach y,$(AAR),$(DL)/GHS_POP_E$(y)_1km.zip) $(DL)/ne_populated_places.geojson $(DL)/ne_countries.geojson $(DL)/ne_land.geojson $(DL)/ne_graenser.geojson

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
	$(CURL) -o $@.part $(NE_LAND)
	@mv $@.part $@

# 2) Sum 1 km -> KM km (reads straight from the zip, no unpacking)
$(BUILD)/$(KM)km/pop_%.npz: $(DL)/GHS_POP_E%_1km.zip
	$(PYTHON) $(SCRIPT) aggreger $< $(KM) $@

# 3) Cities, coastline, borders
$(BYER): $(DL)/ne_populated_places.geojson
	$(PYTHON) $(SCRIPT) byer $< $(MINPOP) $@

$(DL)/ne_land.geojson:
	@mkdir -p $(DL)
	$(CURL) -o $@.part $(NE_KYST)
	@mv $@.part $@

$(BUILD)/kyst.json: $(DL)/ne_land.geojson
	$(PYTHON) $(SCRIPT) kyst $< $@

$(DL)/ne_graenser.geojson:
	@mkdir -p $(DL)
	$(CURL) -o $@.part $(NE_GR)
	@mv $@.part $@

$(BUILD)/graenser.json: $(DL)/ne_graenser.geojson $(SCRIPT)
	$(PYTHON) $(SCRIPT) graenser $< $@

# Countries rasterised to the same grid (uses the first year's grid as template)
$(LANDE): $(DL)/ne_countries.geojson $(firstword $(AGG)) $(SCRIPT)
	$(PYTHON) $(SCRIPT) lande $< $(word 2,$^) $@

# Parameters: rewritten only when KM/AAR/MINPOP change -> then everything is repacked
PARAM := $(BUILD)/parametre.txt
$(PARAM): FORCE
	@mkdir -p $(BUILD)
	@echo "KM=$(KM) AAR=$(AAR) MINPOP=$(MINPOP)" | cmp -s - $@ || echo "KM=$(KM) AAR=$(AAR) MINPOP=$(MINPOP)" > $@

# 4) Pack for the web map
$(UD): $(AGG) $(BYER) $(LANDE) $(BUILD)/kyst.json $(SCRIPT) $(PARAM)
	$(PYTHON) $(SCRIPT) pak $@ $(BYER) $(LANDE) $(BUILD)/kyst.json $(AGG)

FORCE:

web: web/data/data.json

web/data/data.json: $(UD) $(BUILD)/kyst.json $(BUILD)/graenser.json $(SCRIPT)
	rm -rf web/data
	$(PYTHON) $(SCRIPT) web $< web/data
	cp $(BUILD)/kyst.json web/data/kyst.json
	cp $(BUILD)/graenser.json web/data/graenser.json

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

clean:
	rm -rf $(BUILD) $(UD) web/data spikemap.html

distclean: clean
	rm -rf $(DL)
