                                                                                    

                                                        
                
   
from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Flask, jsonify, request, send_from_directory
from skyfield.api import EarthSatellite, load, wgs84

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))
from scripts.build_dataset import (
    CACHE_PATH,
    DATA_DIR,
    build,
    compute_passes,
    fetch_omm,
    read_config,
)
from scripts.esp32_serial import build_next_pass_line, validate_ack_line
from scripts.live_orbit import LiveOmmUnavailable, get_live_omm

GEOCODE_CACHE_PATH = DATA_DIR / "geocode_cache.json"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
APP_USER_AGENT = "GeoPass-TCC-Student-Prototype/0.2 (local educational use)"
app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 1 * 1024 * 1024
_geocode_lock = threading.Lock()
_last_geocode_request = 0.0
_pass_cache: dict[str, tuple[float, dict]] = {}
_dataset_cache: tuple[float, dict] | None = None
DATASET_CACHE_TTL_SECONDS = 15 * 60


@app.errorhandler(413)
def request_too_large(error):
    if request.path.startswith("/api/"):
        return jsonify({"error": "A requisição excede o limite de 1 MiB."}), 413
    return "Payload too large", 413


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(self), serial=(self)")
    return response


def list_serial_ports() -> list[dict[str, str]]:
                                                                                
    from serial.tools import list_ports

    return [
        {"device": item.device, "description": item.description or item.device}
        for item in list_ports.comports()
    ]


def write_serial_message(port: str, message: str, satellite_id: str) -> str:
                                                                             
    import serial

    with serial.Serial(port=port, baudrate=115200, timeout=0.25, write_timeout=2) as device:
                                                                    
        time.sleep(2.0)
        device.reset_input_buffer()
        device.write(message.encode("ascii"))
        device.flush()
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            raw = device.readline()
            if not raw:
                continue
            response = raw.decode("ascii", errors="replace").strip()
            if response.startswith(("ACK|", "ERR|")):
                try:
                    validate_ack_line(response, satellite_id)
                except ValueError as exc:
                    raise RuntimeError(str(exc)) from exc
                return response
    raise TimeoutError("O ESP32 não confirmou o recebimento em até 4 segundos.")


def get_omm_records(config: dict) -> list[dict]:
                                                                                               
    records, _source = fetch_omm(config, refresh=False)
    return records


def get_satellites(selected_ids: list[str] | None = None):
    config = read_config()
    records = get_omm_records(config)
    ts = load.timescale(builtin=True)
    configured_ids = {str(value) for value in config.get("satellite_ids", [])}
    selected = {str(value) for value in (selected_ids or [])}
    allowed_ids = selected or configured_ids
    limit = min(int(config.get("max_satellites", 40)), 12)
    satellites = []
    for record in records:
        sat_id = str(record.get("NORAD_CAT_ID", ""))
        if allowed_ids and sat_id not in allowed_ids:
            continue
        try:
            satellites.append(EarthSatellite.from_omm(ts, record))
        except Exception:  # nosec B112 - registro OMM inválido é descartado, sem interromper o conjunto
            continue
        if len(satellites) >= limit:
            break
    if not satellites:
        raise ValueError("Nenhum satélite válido selecionado. Rode primeiro scripts/build_dataset.py.")
    return config, ts, satellites


def suggest_brazil_timezone(row: dict, lat: float, lon: float) -> str | None:
                                                                              

                                                                              
                                                                               
       
    address = row.get("address") or {}
    if str(address.get("country_code", "")).lower() != "br":
        return None
    if -5.5 <= lat <= 0 and -35.5 <= lon <= -32.5:
        return "America/Noronha"
    state_code = str(address.get("ISO3166-2-lvl4", "")).split("-")[-1].upper()
    if state_code == "AC" or (state_code == "AM" and lon < -66.5) or lon < -68.0:
        return "America/Rio_Branco"
    if state_code in {"AM", "RO", "RR", "MT", "MS"}:
        return "America/Manaus"
    return "America/Sao_Paulo"


def _load_geocode_cache() -> dict:
    try:
        value = json.loads(GEOCODE_CACHE_PATH.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def search_city(query: str) -> list[dict]:
                                                                                        
    cleaned = " ".join(query.split())
    if len(cleaned) < 2 or len(cleaned) > 120:
        raise ValueError("Digite o nome de uma cidade ou local (2 a 120 caracteres).")
    key = cleaned.casefold()
    cache = _load_geocode_cache()
    entry = cache.get(key)
    if isinstance(entry, dict) and isinstance(entry.get("results"), list):
        return entry["results"]

    global _last_geocode_request
    with _geocode_lock:
        wait = 1.05 - (time.monotonic() - _last_geocode_request)
        if wait > 0:
            time.sleep(wait)
        params = urlencode({
            "q": cleaned,
            "format": "jsonv2",
            "limit": 5,
            "addressdetails": 1,
            "accept-language": "pt-BR,pt,en",
        })
        req = Request(
            f"{NOMINATIM_URL}?{params}",
            headers={"User-Agent": APP_USER_AGENT, "Accept": "application/json"},
        )
        with urlopen(req, timeout=15) as response:  # nosec B310 - URL fixa HTTPS do Nominatim
            rows = json.loads(response.read().decode("utf-8"))
        _last_geocode_request = time.monotonic()

    results = []
    for row in rows[:5]:
        try:
            lat, lon = float(row["lat"]), float(row["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        results.append({
            "name": str(row.get("display_name", cleaned))[:240],
            "latitude": lat,
            "longitude": lon,
            "timezone": suggest_brazil_timezone(row, lat, lon),
        })
    cache[key] = {
        "queried_at_utc": datetime.now(timezone.utc).isoformat(),
        "results": results,
    }
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        GEOCODE_CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
                                                                                        
        app.logger.debug("Cache Nominatim não persistido neste ambiente.")
    return results


@app.get("/api/esp32/ports")
def esp32_ports():
    if os.environ.get("VERCEL") == "1":
        return jsonify({"error": "A função na nuvem não acessa portas USB do computador. Conecte a placa pelo Web Serial no navegador."}), 501
    try:
        return jsonify({"ports": list_serial_ports()})
    except ImportError:
        return jsonify({"error": "pySerial não está instalado. Rode: python -m pip install -r requirements.txt"}), 503
    except Exception as exc:
        app.logger.exception("Falha ao listar portas seriais")
        return jsonify({"error": "Não consegui listar as portas seriais neste ambiente."}), 502


@app.post("/api/esp32/send")
def esp32_send():
    if os.environ.get("VERCEL") == "1":
        return jsonify({"error": "A função na nuvem não acessa a porta USB do computador. Use o botão Conectar ESP32 na página."}), 501
    payload = request.get_json(silent=True) or {}
    port = str(payload.get("port", "")).strip()
    try:
        if not port or len(port) > 128:
            raise ValueError("Escolha uma porta serial válida.")
        event = payload.get("pass")
        message = build_next_pass_line(event)
        satellite_id = message.split("|", 3)[2]
        available = {item["device"] for item in list_serial_ports()}
        if port not in available:
            raise ValueError("Essa porta não aparece como conectada. Atualize a lista e confira o cabo/porta.")
        ack = write_serial_message(port, message, satellite_id)
        return jsonify({
            "sent": True,
            "port": port,
            "satellite_id": satellite_id,
            "message": message.strip(),
            "ack": ack,
        })
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except ImportError:
        return jsonify({"error": "pySerial não está instalado. Rode: python -m pip install -r requirements.txt"}), 503
    except TimeoutError as exc:
        return jsonify({"error": str(exc)}), 504
    except Exception as exc:
        app.logger.exception("Falha no envio serial ao ESP32")
        return jsonify({"error": "Falha ao enviar a mensagem ao ESP32."}), 502



@app.get("/api/live/omm")
def live_omm():
    """Entrega os elementos OMM da ISS com cache e fallback de snapshot."""
    snapshot_path = DATA_DIR / "live_omm_snapshot.json"
    try:
        payload, ttl = get_live_omm(
            snapshot_path,
            persist_snapshot=os.environ.get("VERCEL") != "1",
            force_refresh=request.args.get("refresh") == "1",
        )
        response = jsonify(payload)
        response.headers["Cache-Control"] = f"public, s-maxage={min(max(ttl, 60), 21600)}, stale-while-revalidate=3600"
        return response
    except LiveOmmUnavailable as exc:
        return jsonify({"error": str(exc), "code": "live_omm_unavailable"}), 503
    except Exception as exc:
        app.logger.exception("Falha ao obter elementos OMM ao vivo")
        return jsonify({"error": "Elementos orbitais indisponíveis no momento.", "code": "live_omm_error"}), 502


def _read_dataset_fallback() -> dict:
    """Lê o último dataset publicado quando a CelesTrak está indisponível."""
    candidates = (DATA_DIR / "passes.json", ROOT / "public" / "data" / "passes.json")
    for path in candidates:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(value, dict) and value.get("locations") and value.get("satellites"):
                value = dict(value)
                value["data_delivery"] = "build_snapshot_stale"
                value["warning"] = "A CelesTrak não respondeu; exibindo o último dataset publicado."
                return value
        except (OSError, json.JSONDecodeError, TypeError):
            continue
    raise RuntimeError("Não há dataset publicado para usar como fallback.")


@app.get("/api/dataset")
def dataset():
    """Calcula um dataset novo sem depender de um commit para atualizar a órbita.

    O resultado fica apenas em memória por 15 minutos. Em Vercel, instâncias novas
    baixam novamente os OMM da CelesTrak; se a fonte falhar, o último dataset
    publicado continua disponível e é marcado como contingência.
    """
    global _dataset_cache
    now = time.monotonic()
    force_refresh = request.args.get("refresh") == "1"
    if _dataset_cache and not force_refresh and now - _dataset_cache[0] < DATASET_CACHE_TTL_SECONDS:
        response = jsonify(_dataset_cache[1])
        response.headers["Cache-Control"] = "no-store"
        return response
    try:
        result = build(refresh=True)
        result = dict(result)
        result["data_delivery"] = "live"
        result["source_fetched_at_utc"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        _dataset_cache = (now, result)
    except Exception as exc:
        app.logger.warning("Dataset dinâmico indisponível: %s", exc)
        try:
            result = _read_dataset_fallback()
        except RuntimeError:
            return jsonify({"error": "Dados orbitais indisponíveis no momento.", "code": "dataset_unavailable"}), 503
    response = jsonify(result)
    response.headers["Cache-Control"] = "no-store"
    return response

@app.get("/")
def home():
    return send_from_directory(ROOT / "web", "index.html")


@app.get("/assets/<path:filename>")
def web_asset(filename: str):
    return send_from_directory(ROOT / "web" / "assets", filename)




@app.get("/data/<path:filename>")
def data_file(filename: str):
    return send_from_directory(DATA_DIR, filename)


@app.post("/api/geocode")
def geocode():
    payload = request.get_json(silent=True) or {}
    try:
        query = str(payload.get("query", ""))
        results = search_city(query)
        return jsonify({"results": results, "attribution": "© OpenStreetMap contributors"})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("Falha na busca de cidade")
        return jsonify({"error": "Busca indisponível no momento."}), 502


@app.post("/api/passes")
def passes_for_location():
    payload = request.get_json(silent=True) or {}
    try:
        lat = float(payload.get("latitude"))
        lon = float(payload.get("longitude"))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("Latitude ou longitude fora dos limites válidos.")
        name = " ".join(str(payload.get("name", "Local no mapa")).split())[:240]
        raw_ids = payload.get("satellite_ids", [])
        if not isinstance(raw_ids, list):
            raise ValueError("satellite_ids deve ser uma lista de IDs.")
        selected_ids = list(dict.fromkeys(str(item) for item in raw_ids if str(item).isdigit()))
        if not selected_ids:
            raise ValueError("Marque ao menos um satélite para calcular as passagens.")
        if len(selected_ids) > 12:
            raise ValueError("Selecione no máximo 12 satélites por cálculo nesta versão.")
        zone = str(payload.get("timezone", "UTC")).strip()
        if len(zone) > 80:
            raise ValueError("Fuso horário inválido.")
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Fuso horário inválido; escolha uma opção da lista.")

        cache_key = json.dumps([round(lat, 5), round(lon, 5), sorted(set(selected_ids)), zone])
        cached = _pass_cache.get(cache_key)
        if cached and time.monotonic() - cached[0] < 180:
            return jsonify(cached[1])

        config, ts, satellites = get_satellites(selected_ids)
        start = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        hours = min(max(int(config.get("interval_hours", 24)), 1), 48)
        end = start + timedelta(hours=hours)
        min_elevation = float(config.get("pass_min_elevation_deg", 10.0))
        observer = wgs84.latlon(lat, lon)
        location = {"id": "custom", "name": name, "latitude": lat, "longitude": lon, "timezone": zone}
        found = []
        for sat in satellites:
            found.extend(compute_passes(
                sat, observer, ts, start, end, min_elevation, location
            ))
        found.sort(key=lambda item: item["start_utc"])
        result = {
            "location": {**location, "timezone": zone},
            "generated_at_utc": start.isoformat().replace("+00:00", "Z"),
            "window_end_utc": end.isoformat().replace("+00:00", "Z"),
            "min_elevation_deg": min_elevation,
            "satellite_count": len(satellites),
            "passes": found,
            "notice": "Passagem geométrica calculada com elementos orbitais atuais; não é garantia de visibilidade a olho nu.",
        }
        _pass_cache[cache_key] = (time.monotonic(), result)
        return jsonify(result)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("Falha ao calcular passagem")
        return jsonify({"error": "Não foi possível calcular as passagens. Verifique a conexão e os dados orbitais."}), 500


if __name__ == "__main__":
    print("GeoPass local: http://127.0.0.1:8000")
    print("Para consulta dinâmica, mantenha a janela aberta e use o mapa ou busque uma cidade.")
    app.run(host="127.0.0.1", port=8000, debug=False)
