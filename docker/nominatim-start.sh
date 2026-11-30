#!/bin/bash
set -euo pipefail

cache="${NOMINATIM_OSM2PGSQL_CACHE:-128}"
if [[ ! "$cache" =~ ^[1-9][0-9]*$ ]]; then
    echo "NOMINATIM_OSM2PGSQL_CACHE must be a positive integer." >&2
    exit 1
fi

init_script=/app/init.sh
if ! grep -Fq -- "--osm2pgsql-cache $cache" "$init_script"; then
    expected='nominatim import --osm-file $OSMFILE --threads $THREADS --reverse-only'
    if ! grep -Fq -- "$expected" "$init_script"; then
        echo "The Nominatim image import command changed; refusing to start without applying the memory limit." >&2
        exit 1
    fi

    sed -i 's|--threads [$]THREADS --reverse-only|--threads $THREADS --osm2pgsql-cache '"$cache"' --reverse-only|' "$init_script"
fi

pg_ctl_config=/etc/postgresql/16/main/pg_ctl.conf
if [[ -f "$pg_ctl_config" ]] && ! grep -Eq "^pg_ctl_options = '.*(^|[[:space:]])-t([[:space:]]|$)" "$pg_ctl_config"; then
    sed -i "s|^pg_ctl_options = '.*'$|pg_ctl_options = '-t 900'|" "$pg_ctl_config"
fi

supplement_marker=/var/lib/postgresql/16/main/central-zone-import-finished
if [[ ! -f "$supplement_marker" ]]; then
    supplement_url="${NOMINATIM_SUPPLEMENTAL_PBF_URL:-}"
    supplement_md5="${NOMINATIM_SUPPLEMENTAL_PBF_MD5:-}"
    supplement_path=/nominatim-import-data/central-zone.osm.pbf
    supplement_temp="${supplement_path}.tmp"

    if [[ -z "$supplement_url" || ! "$supplement_md5" =~ ^[[:xdigit:]]{32}$ ]]; then
        echo "A valid supplemental OSM PBF URL and MD5 checksum are required." >&2
        exit 1
    fi

    mkdir -p /nominatim-import-data
    actual_md5=""
    if [[ -s "$supplement_path" ]]; then
        actual_md5="$(md5sum "$supplement_path" | awk '{print $1}')"
    fi

    if [[ "$actual_md5" != "$supplement_md5" ]]; then
        rm -f "$supplement_temp"
        curl --fail-with-body --location --retry 3 "$supplement_url" --output "$supplement_temp"
        actual_md5="$(md5sum "$supplement_temp" | awk '{print $1}')"
        if [[ "$actual_md5" != "$supplement_md5" ]]; then
            echo "Supplemental OSM PBF checksum mismatch; refusing to import." >&2
            rm -f "$supplement_temp"
            exit 1
        fi
        mv "$supplement_temp" "$supplement_path"
    fi

    start_script=/app/start.sh
    supplement_hook=/app/nominatim-add-region.sh
    if ! grep -Fq "$supplement_hook" "$start_script"; then
        if ! grep -Fxq "service postgresql start" "$start_script"; then
            echo "Could not locate PostgreSQL startup in the Nominatim image." >&2
            exit 1
        fi
        sed -i "/^service postgresql start$/a $supplement_hook" "$start_script"
    fi
fi

exec /app/start.sh
