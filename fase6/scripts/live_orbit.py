from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

try:
    from celestrak import GATE, ISS_GATE_KEY, CelestrakError, fetch_omm_csv
except ImportError:  # importado como scripts.live_orbit
    from scripts.celestrak import GATE, ISS_GATE_KEY, CelestrakError, fetch_omm_csv

NORAD_ID = "25544"
SOURCE_NAME = "CelesTrak GP · OMM CSV"
SOURCE_BASE_URL = "https://celestrak.org/NORAD/elements/gp.php"
SOURCE_URL = f"{SOURCE_BASE_URL}?{urlencode({'CATNR': NORAD_ID, 'FORMAT': 'CSV'})}"
USER_AGENT = "GeoPass-Student-Prototype/1.0 (educational project)"
CACHE_TTL_SECONDS = 6 * 60 * 60
STALE_FALLBACK_TTL_SECONDS = 300
EPOCH_MAX_AGE_SECONDS = 72 * 3600
EPOCH_FUTURE_TOLERANCE_SECONDS = 300
REQUEST_TIMEOUT_SECONDS = 12
REQUIRED_NUMERIC_FIELDS = (
    "MEAN_MOTION",
    "ECCENTRICITY",
    "INCLINATION",
    "RA_OF_ASC_NODE",
    "ARG_OF_PERICENTER",
    "MEAN_ANOMALY",
    "BSTAR",
    "MEAN_MOTION_DOT",
    "MEAN_MOTION_DDOT",
)


class LiveOmmUnavailable(RuntimeError):
    """Raised when neither a valid source response nor a usable snapshot exists."""

    def __init__(self, message: str, *, error_class: str = "unavailable",
                 next_allowed_utc=None):
        super().__init__(message)
        self.error_class = error_class
        self.next_allowed_utc = next_allowed_utc


def parse_utc(value: str) -> datetime:
    cleaned = str(value).strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    result = datetime.fromisoformat(cleaned)
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def format_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def epoch_age_seconds(epoch_utc, now):
    return (now - parse_utc(epoch_utc)).total_seconds()

def epoch_is_usable(epoch_utc, now):
    try: age = epoch_age_seconds(epoch_utc, now)
    except Exception: return False
    return -EPOCH_FUTURE_TOLERANCE_SECONDS <= age <= EPOCH_MAX_AGE_SECONDS

def ttl_capped_by_epoch(ttl, epoch_utc, now):
    try: remaining = EPOCH_MAX_AGE_SECONDS - epoch_age_seconds(epoch_utc, now)
    except Exception: return 0
    # int() trunca em direção a zero: nunca arredonda a validade para cima.
    return max(0, min(int(ttl), int(remaining)))

def validate_omm_record(record: object) -> dict:
    if not isinstance(record, dict):
        raise ValueError("O registro OMM precisa ser um objeto JSON.")
    if str(record.get("NORAD_CAT_ID", "")) != NORAD_ID:
        raise ValueError("O registro OMM não identifica a ISS (NORAD 25544).")
    for key in ("OBJECT_NAME", "OBJECT_ID", "EPOCH"):
        if not str(record.get(key, "")).strip():
            raise ValueError(f"Campo OMM obrigatório ausente: {key}.")
    parse_utc(record["EPOCH"])
    numeric = {}
    for key in REQUIRED_NUMERIC_FIELDS:
        try:
            numeric[key] = float(record[key])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Campo OMM inválido: {key}.") from exc
        if not math.isfinite(numeric[key]):
            raise ValueError(f"Campo OMM não finito: {key}.")
    if numeric["MEAN_MOTION"] <= 0:
        raise ValueError("MEAN_MOTION deve ser positivo.")
    if not 0 <= numeric["ECCENTRICITY"] < 1:
        raise ValueError("ECCENTRICITY deve estar no intervalo [0, 1).")
    if not 0 <= numeric["INCLINATION"] <= 180:
        raise ValueError("INCLINATION deve estar entre 0° e 180°.")
    return dict(record)


def make_omm_payload(
    record: object,
    *,
    source: str = SOURCE_NAME,
    fetched_at_utc: datetime | str | None = None,
    delivery: str = "live",
) -> dict:
    valid = validate_omm_record(record)
    fetched = parse_utc(fetched_at_utc) if isinstance(fetched_at_utc, str) else (fetched_at_utc or datetime.now(timezone.utc))
    return {
        "satellite": {
            "name": str(valid["OBJECT_NAME"]),
            "object_id": str(valid["OBJECT_ID"]),
            "norad_id": NORAD_ID,
        },
        "source": source,
        "source_url": SOURCE_URL,
        "fetched_at_utc": format_utc(fetched),
        "epoch_utc": format_utc(parse_utc(valid["EPOCH"])),
        "delivery": delivery,
        "elements": valid,
    }


def build_snapshot(records: object, _source: str, fetched_at_utc: datetime) -> dict | None:
    if not isinstance(records, list):
        return None
    record = next((item for item in records if isinstance(item, dict) and str(item.get("NORAD_CAT_ID", "")) == NORAD_ID), None)
    if record is None:
        return None
    try:
        return make_omm_payload(
            record,
            source=SOURCE_NAME,
            fetched_at_utc=fetched_at_utc,
            delivery="build_snapshot",
        )
    except ValueError:
        return None


def read_snapshot(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            return None
        normalized = make_omm_payload(
            value.get("elements"),
            source=str(value.get("source", SOURCE_NAME)),
            fetched_at_utc=str(value.get("fetched_at_utc", "")),
            delivery=str(value.get("delivery", "build_snapshot")),
        )
        return normalized
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None


def fetch_live_omm(now: datetime | None = None, *, opener=None, gate=None,
                   gate_key: str = ISS_GATE_KEY) -> dict:
    """Uma transferência CATNR=25544 em CSV+gzip, sob o gate de 2 h."""
    query = urlencode({"CATNR": NORAD_ID, "FORMAT": "CSV"})
    url = f"{SOURCE_BASE_URL}?{query}"
    try:
        body = fetch_omm_csv(url, key=gate_key, user_agent=USER_AGENT,
                             timeout=REQUEST_TIMEOUT_SECONDS,
                             opener=opener, now=now, gate=gate)
    except CelestrakError as exc:
        raise LiveOmmUnavailable(
            "A fonte orbital CelesTrak não respondeu com dados OMM válidos.",
            error_class=exc.error_class, next_allowed_utc=exc.next_allowed_utc,
        ) from exc
    record = next((item for item in body if str(item.get("NORAD_CAT_ID", "")) == NORAD_ID), None)
    if record is None:
        raise LiveOmmUnavailable("A resposta OMM não contém a ISS (NORAD 25544).",
                                 error_class="invalid_payload")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if not epoch_is_usable(record.get("EPOCH", ""), current):
        raise LiveOmmUnavailable("Elementos recebidos com época antiga, futura ou inválida; rejeitados sem substituir o snapshot.", error_class="invalid_payload")
    try:
        return make_omm_payload(record, source=SOURCE_NAME, fetched_at_utc=current, delivery="live")
    except ValueError as exc:
        raise LiveOmmUnavailable("O registro recebido da CelesTrak falhou na validação OMM.",
                                 error_class="invalid_payload") from exc


def get_live_omm(
    snapshot_path: Path,
    *,
    now: datetime | None = None,
    fetcher=fetch_live_omm,
    persist_snapshot: bool = False,
    force_refresh: bool = False,
    gate=None,
) -> tuple[dict, int]:
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    gate = gate or GATE
    key = ISS_GATE_KEY
    snapshot = read_snapshot(snapshot_path)
    snapshot_age = None
    if snapshot is not None:
        try:
            snapshot_age = (current - parse_utc(snapshot["fetched_at_utc"])).total_seconds()
        except (TypeError, ValueError):
            snapshot_age = None
        # Só semeia o gate se a época é utilizável: snapshot antigo recarimbado
        # não pode bloquear a transferência que traria elementos recentes.
        if snapshot_age is not None and snapshot_age >= 0 and epoch_is_usable(snapshot.get("epoch_utc",""), current):
            gate.seed(key, last_success_utc=parse_utc(snapshot["fetched_at_utc"]))
    epoch_usable = snapshot is not None and epoch_is_usable(snapshot.get("epoch_utc",""), current)
    # refresh=1 não ignora o ciclo de 2 h do provedor.
    # Época >72h/futura/inválida nunca é servida como atual: força tentativa runtime sob gate.
    if epoch_usable and snapshot_age is not None and 0 <= snapshot_age < 2 * 3600:
        cached = dict(snapshot)
        cached["delivery"] = "build_snapshot"
        return cached, ttl_capped_by_epoch(int(CACHE_TTL_SECONDS - snapshot_age), cached.get("epoch_utc",""), current)
    if epoch_usable and not force_refresh and snapshot_age is not None \
            and 0 <= snapshot_age < CACHE_TTL_SECONDS:
        cached = dict(snapshot)
        cached["delivery"] = "build_snapshot"
        remaining = int(CACHE_TTL_SECONDS - snapshot_age)
        return cached, ttl_capped_by_epoch(remaining, cached.get("epoch_utc",""), current)
    blocked_until = gate.next_allowed(key, current)
    if blocked_until is not None:
        if snapshot is None:
            raise LiveOmmUnavailable(
                "Consulta à CelesTrak aguardando o ciclo de atualização.",
                error_class="local_rate_limit", next_allowed_utc=blocked_until)
        fallback = dict(snapshot)
        fallback["delivery"] = "build_snapshot_stale"
        fallback["warning"] = "Não foi possível obter elementos recentes da CelesTrak (aguardando o ciclo de atualização); snapshot antigo identificado, posição indisponível se época >72 h."
        return fallback, ttl_capped_by_epoch(STALE_FALLBACK_TTL_SECONDS, fallback.get("epoch_utc",""), current)
    try:
        payload = fetcher(now=current)
        if not isinstance(payload, dict) or not epoch_is_usable(payload.get("epoch_utc",""), current):
            raise LiveOmmUnavailable("Elementos recebidos com época inutilizável; rejeitados.", error_class="invalid_payload")
        if epoch_usable and parse_utc(payload["epoch_utc"]) < parse_utc(snapshot["epoch_utc"]):
            cached = dict(snapshot); cached["delivery"] = "build_snapshot"
            return cached, ttl_capped_by_epoch(STALE_FALLBACK_TTL_SECONDS, cached.get("epoch_utc",""), current)
        gate.record_success(key, current)
        if persist_snapshot:
            try:
                snapshot_path.parent.mkdir(parents=True, exist_ok=True)
                temporary_path = snapshot_path.with_name(f"{snapshot_path.name}.tmp")
                temporary_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                temporary_path.replace(snapshot_path)
            except OSError:
                pass
        return payload, ttl_capped_by_epoch(CACHE_TTL_SECONDS, payload.get("epoch_utc",""), current)
    except LiveOmmUnavailable as exc:
        if getattr(exc, "error_class", None) != "local_rate_limit":
            from datetime import timedelta as _td
            cooldown = _td(minutes=15) if exc.error_class in (
                "server_busy", "timeout", "dns", "connection_closed", "network",
                "invalid_payload", "unavailable") else _td(hours=2)
            gate.record_failure(key, current, exc.error_class, cooldown)
        if snapshot is None:
            raise
        fallback = dict(snapshot)
        fallback["delivery"] = "build_snapshot_stale"
        fallback["warning"] = str(exc)
        return fallback, ttl_capped_by_epoch(STALE_FALLBACK_TTL_SECONDS, fallback.get("epoch_utc",""), current)
