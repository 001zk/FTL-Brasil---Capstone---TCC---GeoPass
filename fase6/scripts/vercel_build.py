                                          

                                                                                 
                                                                          
   
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from build_dataset import DATA_DIR, OUTPUT_PATH, build, fetch_omm, read_config
from live_orbit import build_snapshot


def copy_web_assets(web_dir: Path, public_dir: Path) -> None:
    public_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(web_dir, public_dir, dirs_exist_ok=True)


def main() -> int:
    dataset = build(refresh=True)
    encoded = json.dumps(dataset, ensure_ascii=False, indent=2)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(encoded, encoding="utf-8")

    public_dir = ROOT / "public"
    copy_web_assets(ROOT / "web", public_dir)
    public_data_dir = public_dir / "data"
    public_data_dir.mkdir(parents=True, exist_ok=True)
    (public_data_dir / "passes.json").write_text(encoded, encoding="utf-8")

    records, source = fetch_omm(read_config(), refresh=False)
    # fetched_at honesto: cache/snapshot antigo não ganha data de obtenção nova.
    import datetime as _dt, json as _json
    fetched = _dt.datetime.now(_dt.timezone.utc)
    if str(source).startswith(('cache local', 'snapshot anterior')):
        try:
            prev = _json.loads((DATA_DIR / 'live_omm_snapshot.json').read_text(encoding='utf-8'))
            fetched = _dt.datetime.fromisoformat(str(prev['fetched_at_utc']).replace('Z', '+00:00'))
        except Exception:
            # Sem fetched anterior confiável: usa a época como limite honesto,
            # nunca a hora do build sobre elementos antigos.
            try:
                iss = next(r for r in records if str(r.get('NORAD_CAT_ID')) == '25544')
                fetched = _dt.datetime.fromisoformat(str(iss['EPOCH']).replace('Z', '+00:00'))
                if fetched.tzinfo is None: fetched = fetched.replace(tzinfo=_dt.timezone.utc)
            except Exception:
                pass
    snapshot = build_snapshot(records, source, fetched)
    if snapshot is None:
        raise RuntimeError('O build não encontrou um registro OMM válido da ISS (NORAD 25544).')
    (DATA_DIR / 'live_omm_snapshot.json').write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding='utf-8')
    (public_data_dir / 'live_omm_snapshot.json').write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding='utf-8')

    print(
        "Vercel build OK: "
        f"{len(dataset['satellites'])} satélites, "
        f"{len(dataset['passes'])} passagens, "
        f"{len(dataset['locations'])} localidades."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
