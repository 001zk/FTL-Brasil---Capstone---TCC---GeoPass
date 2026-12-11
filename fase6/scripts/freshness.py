"""Governança de frescor dos elementos orbitais.

A idade é calculada a partir da época orbital (campo EPOCH do OMM /
``satellite.epoch`` do Skyfield), nunca da data de modificação do arquivo
de cache. As faixas abaixo são uma política de comunicação (escolha de
desenho), não um limiar científico validado: 24 h e 72 h apenas separam
rótulos de alerta. Em especial, 72 h é o mesmo valor usado para bloquear
a vista Ao Vivo, reutilizado aqui só como fronteira de classificação.
"""
from __future__ import annotations

from datetime import datetime, timezone

RECENT_MAX_HOURS = 24.0
AGING_MAX_HOURS = 72.0
# Tolerância para relógios levemente adiantados, igual à do Ao Vivo (300 s).
FUTURE_TOLERANCE_SECONDS = 300.0

_LABELS = {
    "recent": "recentes",
    "aging": "envelhecidos",
    "old": "antigos",
    "unknown": "sem época verificável",
    "invalid": "com época inválida ou futura",
}
_SEVERITY = {"recent": 0, "aging": 1, "unknown": 2, "invalid": 3, "old": 4}


def parse_epoch(value) -> datetime | None:
    """Converte EPOCH/epoch_utc em datetime UTC; None se ausente/inválido."""
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def classify_freshness(epoch_value, now: datetime | None = None) -> dict:
    """Classifica um conjunto de elementos pela idade da sua época."""
    now = now or datetime.now(timezone.utc)
    epoch = parse_epoch(epoch_value)
    if epoch is None:
        status = "unknown" if epoch_value in (None, "") else "invalid"
        return {"epoch_utc": None, "age_hours": None, "status": status,
                "label": _LABELS[status]}
    age_seconds = (now - epoch).total_seconds()
    if age_seconds < -FUTURE_TOLERANCE_SECONDS:
        status = "invalid"
    elif age_seconds <= RECENT_MAX_HOURS * 3600:
        status = "recent"
    elif age_seconds <= AGING_MAX_HOURS * 3600:
        status = "aging"
    else:
        status = "old"
    return {
        "epoch_utc": epoch.isoformat().replace("+00:00", "Z"),
        "age_hours": round(age_seconds / 3600.0, 2),
        "status": status,
        "label": _LABELS[status],
    }


def satellite_freshness(satellite_id, name, epoch_value, now=None) -> dict:
    return {"satellite_id": str(satellite_id), "satellite_name": name,
            **classify_freshness(epoch_value, now)}


def summarize_freshness(items: list[dict]) -> dict:
    """Resumo honesto de um conjunto com idades possivelmente mistas."""
    if not items:
        return {"status": "unknown", "label": _LABELS["unknown"],
                "max_age_hours": None, "counts": {}}
    counts: dict[str, int] = {}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    worst = max(items, key=lambda i: _SEVERITY[i["status"]])["status"]
    ages = [i["age_hours"] for i in items if i["age_hours"] is not None]
    return {"status": worst, "label": _LABELS[worst],
            "max_age_hours": max(ages) if ages else None, "counts": counts}


def freshness_notice(summary: dict) -> str:
    """Aviso ao usuário que nunca afirma atualidade sem evidência."""
    base = "Passagem geométrica calculada; não é garantia de visibilidade a olho nu."
    status = summary.get("status")
    max_age = summary.get("max_age_hours")
    age_text = f" (idade máxima de {max_age:.1f} h desde a época)" if max_age is not None else ""
    if status == "recent":
        return f"Passagem geométrica calculada com elementos orbitais recentes{age_text}; não é garantia de visibilidade a olho nu."
    if status == "aging":
        return f"Atenção: elementos orbitais envelhecidos{age_text}; a previsão pode perder precisão. {base}"
    if status == "old":
        return f"Atenção: elementos orbitais antigos{age_text}; trate os horários como estimativa degradada, não como previsão atual. {base}"
    return f"Atenção: não foi possível verificar a época dos elementos orbitais. {base}"
