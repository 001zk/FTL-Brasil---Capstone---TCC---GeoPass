"""Cliente CelesTrak conforme à política de uso (Missão 06).

Regras implementadas: no máximo uma transferência por conjunto a cada
2 horas (ciclo de atualização GP), FORMAT=CSV, gzip solicitado e
descomprimido manualmente, parada sem retry imediato após qualquer
falha, e erros classificados para log/fallback. Nenhuma requisição é
feita por este módulo sem passar pelo TransferGate.
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import logging
import socket
import threading
from datetime import datetime, timedelta, timezone
from http.client import RemoteDisconnected
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

logger = logging.getLogger("geopass.celestrak")

MIN_TRANSFER_INTERVAL = timedelta(hours=2)
SERVER_BUSY_COOLDOWN = timedelta(minutes=15)
TRANSPORT_COOLDOWN = timedelta(minutes=15)
STOP_COOLDOWN = timedelta(hours=2)  # 301/403/404/429: parar e reportar

# Limites de payload (M3): o conjunto STATIONS atual tem ~17 registros
# (source_omm.json versionado: ~9 KB; em CSV, menos) e a ISS, 1 registro.
# 1 MiB recebidos / 4 MiB descomprimidos dão margem >100x para crescimento
# do catálogo, mantendo teto firme de memória em ambiente serverless.
MAX_RESPONSE_BYTES = 1 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 4 * 1024 * 1024
_READ_CHUNK_BYTES = 64 * 1024

# Chaves únicas de gate por conjunto: todas as operações do mesmo
# conjunto usam exatamente a mesma chave, sem sufixo de caminho.
STATIONS_GATE_KEY = "STATIONS"
ISS_GATE_KEY = "ISS"

OMM_FIELDS = (
    "OBJECT_NAME", "OBJECT_ID", "EPOCH", "MEAN_MOTION", "ECCENTRICITY",
    "INCLINATION", "RA_OF_ASC_NODE", "ARG_OF_PERICENTER", "MEAN_ANOMALY",
    "EPHEMERIS_TYPE", "CLASSIFICATION_TYPE", "NORAD_CAT_ID",
    "ELEMENT_SET_NO", "REV_AT_EPOCH", "BSTAR", "MEAN_MOTION_DOT",
    "MEAN_MOTION_DDOT",
)
INT_FIELDS = {"EPHEMERIS_TYPE", "NORAD_CAT_ID", "ELEMENT_SET_NO", "REV_AT_EPOCH"}
FLOAT_FIELDS = {
    "MEAN_MOTION", "ECCENTRICITY", "INCLINATION", "RA_OF_ASC_NODE",
    "ARG_OF_PERICENTER", "MEAN_ANOMALY", "BSTAR", "MEAN_MOTION_DOT",
    "MEAN_MOTION_DDOT",
}
REQUIRED_FIELDS = (
    "OBJECT_NAME", "OBJECT_ID", "EPOCH", "NORAD_CAT_ID",
    "MEAN_MOTION", "ECCENTRICITY", "INCLINATION", "RA_OF_ASC_NODE",
    "ARG_OF_PERICENTER", "MEAN_ANOMALY", "BSTAR", "MEAN_MOTION_DOT",
    "MEAN_MOTION_DDOT",
)


class CelestrakError(RuntimeError):
    """Falha classificada da integração; mensagem segura para o usuário."""

    def __init__(self, error_class: str, message: str, *, status: int | None = None,
                 next_allowed_utc: datetime | None = None):
        super().__init__(message)
        self.error_class = error_class
        self.status = status
        self.next_allowed_utc = next_allowed_utc


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if value else None


def _parse_iso(value: object) -> datetime | None:
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)


class TransferGate:
    """Controle de frequência por conjunto, dentro do processo.

    Estado opcionalmente persistido em arquivo JSON (best-effort): em
    serverless o disco é efêmero/somente leitura, então isto NÃO é cache
    compartilhado entre instâncias — ver relatório da Missão 06.
    """

    def __init__(self, state_path: Path | None = None):
        self.state_path = state_path
        self._lock = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._state: dict[str, dict] = {}
        if state_path is not None:
            try:
                loaded = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._state = loaded
            except (OSError, json.JSONDecodeError):
                self._state = {}

    def lock_for(self, key: str) -> threading.Lock:
        with self._lock:
            return self._locks.setdefault(key, threading.Lock())

    def _entry(self, key: str) -> dict:
        return self._state.setdefault(key, {})

    def _save(self) -> None:
        if self.state_path is None:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_name(f"{self.state_path.name}.tmp")
            tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError:
            pass  # disco somente leitura (serverless): estado fica em memória

    def next_allowed(self, key: str, now: datetime) -> datetime | None:
        """Instante da próxima transferência permitida, ou None se liberada."""
        with self._lock:
            entry = self._state.get(key, {})
            candidates = []
            last_success = _parse_iso(entry.get("last_success_utc"))
            if last_success is not None:
                candidates.append(last_success + MIN_TRANSFER_INTERVAL)
            blocked_until = _parse_iso(entry.get("next_allowed_utc"))
            if blocked_until is not None:
                candidates.append(blocked_until)
            future = [c for c in candidates if c > now]
            return max(future) if future else None

    def record_success(self, key: str, now: datetime) -> None:
        with self._lock:
            entry = self._entry(key)
            entry.update(last_success_utc=_iso(now), last_attempt_utc=_iso(now),
                         next_allowed_utc=_iso(now + MIN_TRANSFER_INTERVAL),
                         last_error_class=None)
            self._save()

    def record_failure(self, key: str, now: datetime, error_class: str,
                       cooldown: timedelta) -> datetime:
        next_allowed = now + cooldown
        with self._lock:
            entry = self._entry(key)
            # Falha nunca renova last_success_utc.
            entry.update(last_attempt_utc=_iso(now),
                         next_allowed_utc=_iso(next_allowed),
                         last_error_class=error_class)
            self._save()
        return next_allowed

    def seed(self, key: str, *, last_success_utc: datetime | None = None,
             next_allowed_utc: datetime | None = None) -> None:
        """Semeia estado persistido (snapshot em disco) se ainda ausente."""
        with self._lock:
            entry = self._entry(key)
            if last_success_utc is not None and not entry.get("last_success_utc"):
                entry["last_success_utc"] = _iso(last_success_utc)
            if next_allowed_utc is not None and not entry.get("next_allowed_utc"):
                entry["next_allowed_utc"] = _iso(next_allowed_utc)

    def state(self, key: str) -> dict:
        with self._lock:
            return dict(self._state.get(key, {}))


# Gate global do processo, com uma chave por conjunto
# (STATIONS_GATE_KEY / ISS_GATE_KEY). Escopo: esta instância apenas
# (classificação B — sem garantia global entre instâncias).
GATE = TransferGate()


def parse_omm_csv(text: str) -> list[dict]:
    """CSV OMM -> registros tipados equivalentes ao JSON anterior."""
    if not text or not text.strip():
        raise ValueError("Resposta CSV vazia da CelesTrak.")
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValueError("Resposta CSV sem cabeçalho.")
    missing_columns = [f for f in REQUIRED_FIELDS if f not in reader.fieldnames]
    if missing_columns:
        raise ValueError(f"CSV sem colunas obrigatórias: {', '.join(missing_columns)}.")
    records: list[dict] = []
    for row in reader:
        if row is None or all(v is None or str(v).strip() == "" for v in row.values()):
            continue
        record: dict = {}
        for field in OMM_FIELDS:
            raw = row.get(field)
            if raw is None or str(raw).strip() == "":
                record[field] = None
                continue
            value = str(raw).strip()
            try:
                if field in INT_FIELDS:
                    record[field] = int(value)  # sem truncar IDs de 6-9 dígitos
                elif field in FLOAT_FIELDS:
                    record[field] = float(value)
                else:
                    record[field] = value
            except ValueError as exc:
                raise ValueError(f"Campo OMM inválido no CSV: {field}={value!r}.") from exc
        for field in REQUIRED_FIELDS:
            if record.get(field) is None:
                raise ValueError(f"Campo OMM obrigatório vazio no CSV: {field}.")
        records.append(record)
    if not records:
        raise ValueError("Resposta CSV sem registros OMM.")
    return records


def decode_response_body(body: bytes, content_encoding: str | None) -> str:
    """Descomprime gzip manualmente (urllib não faz isso sozinho).

    Limites M3: rejeita corpo recebido acima de MAX_RESPONSE_BYTES e
    expansão gzip acima de MAX_DECOMPRESSED_BYTES. A descompressão lê
    no máximo limite+1 bytes (streaming via GzipFile), sem alocar o
    conteúdo integral para verificar o tamanho.
    """
    if not body:
        raise ValueError("Resposta vazia da CelesTrak.")
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError(
            f"Resposta da CelesTrak excede o limite de {MAX_RESPONSE_BYTES} bytes.")
    encoding = (content_encoding or "").strip().lower()
    if encoding == "gzip":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
                body = stream.read(MAX_DECOMPRESSED_BYTES + 1)
        except (OSError, EOFError) as exc:
            raise ValueError("Resposta gzip inválida da CelesTrak.") from exc
        if len(body) > MAX_DECOMPRESSED_BYTES:
            raise ValueError(
                "Resposta gzip da CelesTrak excede o limite de "
                f"{MAX_DECOMPRESSED_BYTES} bytes descomprimidos.")
        if not body:
            raise ValueError("Resposta gzip vazia da CelesTrak.")
    elif encoding not in ("", "identity"):
        raise ValueError(f"Content-Encoding não suportado: {encoding}.")
    if len(body) > MAX_DECOMPRESSED_BYTES:
        raise ValueError(
            f"Resposta da CelesTrak excede o limite de {MAX_DECOMPRESSED_BYTES} bytes.")
    return body.decode("utf-8")


def _read_limited(response) -> bytes:
    """Lê a resposta em blocos, abortando ao passar do limite recebido."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = response.read(min(_READ_CHUNK_BYTES, MAX_RESPONSE_BYTES + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise ValueError(
                f"Resposta da CelesTrak excede o limite de {MAX_RESPONSE_BYTES} bytes.")
        chunks.append(chunk)
    return b"".join(chunks)


class _NoRedirectHandler(HTTPRedirectHandler):
    """Não segue redirecionamentos: 301/302/307/308 viram HTTPError.

    Sem isto, o opener padrão do urllib segue o redirect (inclusive
    para outro host) e o ramo "redirect" da classificação nunca é
    alcançado em produção (achado M1 da auditoria 06.3).
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def build_celestrak_opener():
    """Opener de produção: HTTPS padrão, sem seguir redirecionamentos."""
    return build_opener(_NoRedirectHandler())


def _classify_http(status: int) -> tuple[str, timedelta]:
    if status in (301, 302, 307, 308):
        return "redirect", STOP_COOLDOWN
    if status == 403:
        return "blocked", STOP_COOLDOWN
    if status == 404:
        return "not_found", STOP_COOLDOWN
    if status == 429:
        return "rate_limited", STOP_COOLDOWN
    if status in (500, 503):
        return "server_busy", SERVER_BUSY_COOLDOWN
    return "http_error", STOP_COOLDOWN


def _classify_transport(exc: BaseException) -> str:
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, socket.gaierror):
        return "dns"
    if isinstance(reason, RemoteDisconnected) or isinstance(exc, RemoteDisconnected):
        return "connection_closed"
    if isinstance(reason, (TimeoutError, socket.timeout)) or isinstance(exc, TimeoutError):
        return "timeout"
    return "network"


def fetch_omm_csv(url: str, *, key: str, user_agent: str, timeout: float = 30,
                  opener=None, now: datetime | None = None,
                  gate: TransferGate | None = None) -> list[dict]:
    """Uma transferência CSV, sob o gate de 2 h. Sem retry interno."""
    gate = gate or GATE
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    opener = opener or build_celestrak_opener().open
    with gate.lock_for(key):
        blocked_until = gate.next_allowed(key, current)
        if blocked_until is not None:
            raise CelestrakError(
                "local_rate_limit",
                "Transferência CelesTrak aguardando o ciclo de atualização de 2 horas.",
                next_allowed_utc=blocked_until,
            )
        request = Request(url, headers={
            "User-Agent": user_agent,
            "Accept": "text/csv",
            "Accept-Encoding": "gzip",
        })
        try:
            with opener(request, timeout=timeout) as response:  # nosec B310 - URL fixa HTTPS
                status = getattr(response, "status", 200)
                if status != 200:
                    raise HTTPError(url, status, "status inesperado", hdrs=None, fp=None)
                headers = getattr(response, "headers", {}) or {}
                encoding = headers.get("Content-Encoding") if hasattr(headers, "get") else None
                text = decode_response_body(_read_limited(response), encoding)
            records = parse_omm_csv(text)
        except HTTPError as exc:
            error_class, cooldown = _classify_http(exc.code)
            next_allowed = gate.record_failure(key, current, error_class, cooldown)
            location = ""
            if error_class == "redirect" and exc.headers is not None:
                # Só o destino no log técnico; nunca seguido, nunca ao usuário.
                location = f" (Location não seguido: {exc.headers.get('Location', '?')})"
            logger.warning("CelesTrak %s HTTP %s em %s%s; próxima tentativa após %s",
                           error_class, exc.code, url, location, _iso(next_allowed))
            raise CelestrakError(error_class, "A CelesTrak recusou a consulta no momento.",
                                 status=exc.code, next_allowed_utc=next_allowed) from exc
        except (URLError, TimeoutError, OSError) as exc:
            error_class = _classify_transport(exc)
            next_allowed = gate.record_failure(key, current, error_class, TRANSPORT_COOLDOWN)
            logger.warning("CelesTrak %s em %s; próxima tentativa após %s",
                           error_class, url, _iso(next_allowed))
            raise CelestrakError(error_class, "Não foi possível consultar a CelesTrak no momento.",
                                 next_allowed_utc=next_allowed) from exc
        except (ValueError, UnicodeDecodeError) as exc:
            next_allowed = gate.record_failure(key, current, "invalid_payload", TRANSPORT_COOLDOWN)
            logger.warning("CelesTrak invalid_payload em %s: %s", url, exc)
            raise CelestrakError("invalid_payload",
                                 "A CelesTrak retornou dados orbitais inválidos.",
                                 next_allowed_utc=next_allowed) from exc
        gate.record_success(key, current)
        return records
