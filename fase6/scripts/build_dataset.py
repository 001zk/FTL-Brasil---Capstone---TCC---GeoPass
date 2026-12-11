                                                             

                                             
   
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from skyfield.api import EarthSatellite, load, wgs84

from celestrak import GATE, STATIONS_GATE_KEY, CelestrakError, fetch_omm_csv
from freshness import freshness_notice, satellite_freshness, summarize_freshness
from geopass_core import group_event_indices

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config.json"
DATA_DIR = ROOT / "data"
CACHE_PATH = DATA_DIR / "source_omm.json"
OUTPUT_PATH = DATA_DIR / "passes.json"
BASE_URL = "https://celestrak.org/NORAD/elements/gp.php"
USER_AGENT = "GeoPass-Student-Prototype/0.1 (educational project)"


def read_config() -> dict:
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    if not config.get("locations"):
        raise ValueError("Adicione ao menos uma localidade em config.json.")
    for loc in config["locations"]:
        if not (-90 <= float(loc["latitude"]) <= 90):
            raise ValueError(f"Latitude inválida em {loc.get('id')}.")
        if not (-180 <= float(loc["longitude"]) <= 180):
            raise ValueError(f"Longitude inválida em {loc.get('id')}.")
    return config


def _snapshot_meta_path(cache_path: Path) -> Path:
    return cache_path.with_name(f"{cache_path.stem}.meta.json")


def _read_snapshot(cache_path: Path) -> tuple[list[dict] | None, dict]:
    records = None
    try:
        value = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(value, list) and value:
            records = value
    except (OSError, json.JSONDecodeError):
        records = None
    meta: dict = {}
    try:
        loaded = json.loads(_snapshot_meta_path(cache_path).read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            meta = loaded
    except (OSError, json.JSONDecodeError):
        meta = {}
    return records, meta


def _parse_meta_time(value: object) -> datetime | None:
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)


def fetch_omm(config: dict, refresh: bool = False, *, now: datetime | None = None,
              opener=None, gate=None, cache_path: Path | None = None) -> tuple[list[dict], str]:
    """Snapshot STATIONS com no máximo 1 transferência CelesTrak / 2 h.

    refresh=True NÃO ignora o ciclo de atualização do provedor: dentro
    das 2 h desde a última transferência bem-sucedida (ou durante a
    parada após falha), serve o último snapshot válido identificado.
    Falha de transferência preserva e serve o snapshot anterior.
    """
    cache_path = cache_path or CACHE_PATH
    gate = gate or GATE
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    key = STATIONS_GATE_KEY
    snapshot, meta = _read_snapshot(cache_path)
    last_success = _parse_meta_time(meta.get("last_success_utc"))
    if last_success is None and snapshot is not None:
        # Snapshot legado sem metadados: mtime aproxima a transferência.
        try:
            last_success = datetime.fromtimestamp(cache_path.stat().st_mtime, tz=timezone.utc)
        except OSError:
            last_success = None
    gate.seed(key, last_success_utc=last_success,
              next_allowed_utc=_parse_meta_time(meta.get("next_allowed_utc")))

    if snapshot is not None and last_success is not None:
        age_hours = (current - last_success).total_seconds() / 3600
        cache_hours = float(config.get("cache_hours", 12))
        if age_hours < 2:
            return snapshot, f"cache local ({age_hours:.1f} h; ciclo CelesTrak de 2 h)"
        if not refresh and age_hours < cache_hours:
            return snapshot, f"cache local ({age_hours:.1f} h)"

    query = urlencode({"GROUP": config["celestrak_group"].upper(), "FORMAT": "CSV"})
    url = f"{BASE_URL}?{query}"
    try:
        records = fetch_omm_csv(url, key=key, user_agent=USER_AGENT,
                                opener=opener, now=current, gate=gate)
    except CelestrakError as exc:
        try:  # persiste a parada sem tocar no snapshot válido
            state = gate.state(key)
            _snapshot_meta_path(cache_path).write_text(json.dumps({
                "dataset": "STATIONS",
                "last_success_utc": state.get("last_success_utc") or meta.get("last_success_utc"),
                "next_allowed_utc": state.get("next_allowed_utc"),
                "last_error_class": exc.error_class,
                "source_url": url,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
        if snapshot is not None:
            age = ""
            if last_success is not None:
                age = f" de {(current - last_success).total_seconds() / 3600:.1f} h atrás"
            return snapshot, f"snapshot anterior{age} (fallback: {exc.error_class})"
        raise RuntimeError(
            "Dados orbitais indisponíveis: sem snapshot válido e a CelesTrak "
            f"não pôde ser consultada ({exc.error_class})."
        ) from exc

    temp_name = None
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=cache_path.parent, delete=False) as tmp:
            json.dump(records, tmp, ensure_ascii=False, indent=2)
            temp_name = tmp.name
        Path(temp_name).replace(cache_path)
        state = gate.state(key)
        _snapshot_meta_path(cache_path).write_text(json.dumps({
            "dataset": "STATIONS",
            "last_success_utc": state.get("last_success_utc"),
            "next_allowed_utc": state.get("next_allowed_utc"),
            "source_url": url,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        if temp_name:
            try:
                Path(temp_name).unlink(missing_ok=True)
            except OSError:
                pass
    return records, url


def utc_iso(time_obj) -> str:
    return time_obj.utc_datetime().replace(microsecond=0).isoformat().replace("+00:00", "Z")


def compute_track(satellite: EarthSatellite, ts, start: datetime, hours: int, step_minutes: int) -> list[dict]:
    points: list[dict] = []
    count = int(hours * 60 / step_minutes)
    for i in range(count + 1):
        when = start + timedelta(minutes=i * step_minutes)
        position = satellite.at(ts.from_datetime(when))
        subpoint = wgs84.subpoint(position)
        points.append({
            "time_utc": when.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "latitude": round(float(subpoint.latitude.degrees), 5),
            "longitude": round(float(subpoint.longitude.degrees), 5),
        })
    return points


def compute_passes(satellite: EarthSatellite, observer, ts, start: datetime, end: datetime,
                   min_elevation: float, location: dict) -> list[dict]:
    t0 = ts.from_datetime(start)
    t1 = ts.from_datetime(end)
    times, events = satellite.find_events(
        observer, t0, t1, altitude_degrees=min_elevation
    )
    event_list = [int(event) for event in events]
    passes: list[dict] = []

    for rise_i, peak_indices, set_i in group_event_indices(event_list):
        best_peak = max(
            peak_indices,
            key=lambda idx: (satellite - observer).at(times[idx]).altaz()[0].degrees,
        )
        topocentric = (satellite - observer).at(times[best_peak])
        altitude, azimuth, distance = topocentric.altaz()
        passes.append({
            "location_id": location["id"],
            "satellite_id": str(satellite.model.satnum),
            "satellite_name": satellite.name or f"NORAD {satellite.model.satnum}",
            "start_utc": utc_iso(times[rise_i]),
            "peak_utc": utc_iso(times[best_peak]),
            "end_utc": utc_iso(times[set_i]),
            "max_elevation_deg": round(float(altitude.degrees), 2),
            "azimuth_at_peak_deg": round(float(azimuth.degrees), 2),
            "range_km_at_peak": round(float(distance.km), 1),
            "epoch_utc": utc_iso(satellite.epoch),
            "min_elevation_deg": min_elevation,
        })
    return passes


def build(refresh: bool = False) -> dict:
    config = read_config()
    records, source_used = fetch_omm(config, refresh=refresh)
    ts = load.timescale(builtin=True)
    satellites: list[EarthSatellite] = []
    warnings: list[str] = []
    wanted_ids = {str(value) for value in config.get("satellite_ids", [])}

    for record in records:
        sat_id = str(record.get("NORAD_CAT_ID", ""))
        if wanted_ids and sat_id not in wanted_ids:
            continue
        try:
            satellites.append(EarthSatellite.from_omm(ts, record))
        except Exception as exc:                                                        
            warnings.append(f"Ignorado registro {sat_id or '(sem ID)'}: {exc}")

    limit = int(config.get("max_satellites", 40))
    satellites = satellites[:limit]
    if not satellites:
        raise RuntimeError("Nenhum satélite válido após aplicar os filtros do config.json.")

    start = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    hours = int(config.get("interval_hours", 24))
    end = start + timedelta(hours=hours)
    min_elevation = float(config.get("pass_min_elevation_deg", 10.0))
    track_step = int(config.get("track_step_minutes", 10))
    if hours <= 0 or track_step <= 0:
        raise ValueError("interval_hours e track_step_minutes devem ser positivos.")

    satellite_meta = []
    tracks = []
    all_passes = []
    for satellite in satellites:
        sat_id = str(satellite.model.satnum)
        name = satellite.name or f"NORAD {sat_id}"
        fresh = satellite_freshness(sat_id, name, satellite.epoch.utc_datetime(), now=start)
        satellite_meta.append({
            "id": sat_id,
            "name": name,
            "epoch_utc": utc_iso(satellite.epoch),
            "element_age_hours": fresh["age_hours"],
            "element_freshness": fresh["status"],
        })
        tracks.append({
            "satellite_id": sat_id,
            "satellite_name": name,
            "points": compute_track(satellite, ts, start, hours, track_step),
        })
        for location in config["locations"]:
            observer = wgs84.latlon(
                float(location["latitude"]), float(location["longitude"]),
                elevation_m=float(location.get("elevation_m", 0)),
            )
            all_passes.extend(compute_passes(
                satellite, observer, ts, start, end, min_elevation, location
            ))

    all_passes.sort(key=lambda item: (item["location_id"], item["start_utc"]))
    summary = summarize_freshness([
        {"status": m["element_freshness"], "age_hours": m["element_age_hours"]}
        for m in satellite_meta])
    return {
        "project": "GeoPass",
        "generated_at_utc": start.isoformat().replace("+00:00", "Z"),
        "window_end_utc": end.isoformat().replace("+00:00", "Z"),
        "data_source": source_used,
        "data_delivery": "live" if source_used.startswith("http") else "snapshot",
        "celestrak_group": config["celestrak_group"],
        "min_elevation_deg": min_elevation,
        "track_step_minutes": track_step,
        "locations": config["locations"],
        "satellites": satellite_meta,
        "passes": all_passes,
        "tracks": tracks,
        "warnings": warnings,
        "freshness_summary": summary,
        "notice": freshness_notice(summary),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Gera dados de demonstração do GeoPass.")
    parser.add_argument("--refresh", action="store_true", help="Baixa novamente o grupo GP da CelesTrak.")
    args = parser.parse_args()
    try:
        dataset = build(refresh=args.refresh)
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        OUTPUT_PATH.write_text(json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"OK: {len(dataset['satellites'])} satélites; {len(dataset['passes'])} passagens; {len(dataset['locations'])} locais.")
        print(f"Arquivo: {OUTPUT_PATH}")
        print("Nota: horários de passagem são geométricos; confira os avisos de dados e a época orbital.")
        return 0
    except Exception as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
