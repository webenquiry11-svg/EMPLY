# Docker

- Built on Python 3.10 image
- Uses PostgreSQL 16 Database
- Creates admin user with default username - 'admin' & password - 'admin'

# Docker & Docker compose installation

- [Linux Docker Desktop](https://docs.docker.com/desktop/install/linux-install/)
- [Windows Docker Desktop](https://docs.docker.com/desktop/install/windows-install/)
- [Mac Docker Desktop](https://docs.docker.com/desktop/install/mac-install/)

## Build & Run

- Run the standard application stack:

  ```sh
  docker compose up -d --build
  ```

### Attendance place names (optional self-hosted geocoder)

Website attendance still works if the geocoder is unavailable, but the attendance
record will only have GPS coordinates and accuracy until a place name can be
resolved. The self-hosted Nominatim service uses OpenStreetMap North India data and
does not send employee coordinates to a public geocoding API.

To enable place-name lookup, run the application with the `geocoding` profile:

```sh
docker compose --profile geocoding up -d --build
docker compose --profile geocoding logs -f nominatim
```

The first Nominatim start imports Geofabrik's Northern Zone extract and adds the
Central Zone extract to fill coverage gaps in Uttar Pradesh and nearby areas.
The additional extract is checked against its configured MD5 before import and
is added/indexed only once. This can take hours and needs substantial disk,
memory, CPU, and network capacity. Place-name lookup is fully available only
after both imports and indexing complete. Keep the `nominatim-data` and
`nominatim-import-data` Docker volumes; they store the imported map and
supplemental extract and should not be removed during updates or redeploys.

The Compose profile starts Nominatim with one import thread and a 128 MB
`osm2pgsql` cache to reduce peak memory use on Docker Desktop.
The small startup wrapper applies this cache setting to the image's import
command and fails explicitly if that command changes in a future image. It also
allows PostgreSQL up to 15 minutes to recover its database after an interrupted
import instead of repeatedly restarting on the default startup timeout.

The app container connects to Nominatim over the private Compose network at
`http://nominatim:8080/reverse`. The host port `8081` is bound to localhost for
testing and is not the URL used by the app container.

The map download URL defaults to a dated Geofabrik Northern Zone extract, with
matching regional replication updates. The Central Zone supplement also uses a
dated Geofabrik extract. If changing `NOMINATIM_SUPPLEMENTAL_PBF_URL`, update
`NOMINATIM_SUPPLEMENTAL_PBF_MD5` to the matching checksum. The supplement is
imported once into the existing database; it does not replace or reset the
Northern Zone data.

To deploy this setup on Hostinger, use a Linux VPS that supports Docker Engine
and Docker Compose, not shared hosting. Enable the `geocoding` profile there as
shown above and make sure the VPS has enough disk and memory for both Horilla
and the North India Nominatim import. Do not copy the local Docker Desktop port or
resource limits as proof that the VPS is ready. Hostinger VPS plans have
different resources; confirm the selected plan's available disk and RAM before
starting the import.

After the geocoder is ready, older attendance records without a place name can
be backfilled in small batches:

```sh
docker compose exec server python manage.py resolve_attendance_location_names --limit 100
```
