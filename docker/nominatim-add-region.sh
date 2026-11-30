#!/bin/bash
set -euo pipefail

data_marker=/var/lib/postgresql/16/main/central-zone-data-added
complete_marker=/var/lib/postgresql/16/main/central-zone-import-finished
supplement_path=/nominatim-import-data/central-zone.osm.pbf
cache="${NOMINATIM_OSM2PGSQL_CACHE:-128}"
threads="${THREADS:-1}"

if [[ -f "$complete_marker" ]]; then
    exit 0
fi

cd "${PROJECT_DIR:-/nominatim}"

if [[ ! -f "$data_marker" ]]; then
    if [[ ! -s "$supplement_path" ]]; then
        echo "Supplemental Central Zone PBF is missing or empty." >&2
        exit 1
    fi
    sudo -E -u nominatim nominatim add-data \
        --file "$supplement_path" \
        --threads "$threads" \
        --osm2pgsql-cache "$cache"
    touch "$data_marker"
fi

sudo -E -u nominatim nominatim refresh --postcodes
sudo -E -u nominatim nominatim index --threads "$threads"
sudo -E -u nominatim nominatim admin --check-database
touch "$complete_marker"

echo "Supplemental Central Zone data imported and indexed."
