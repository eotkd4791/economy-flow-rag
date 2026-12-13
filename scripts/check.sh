#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
: "${TEST_DATABASE_URL:?TEST_DATABASE_URL is required; skipped tests are not allowed}"
uv sync --frozen
uv run ruff check src tests scripts/smoke_live.py
uv run ruff format --check src tests scripts/smoke_live.py
uv run pyright
report="$(mktemp)"
trap 'rm -f "$report"' EXIT
uv run pytest -q --junitxml="$report"
uv run python - "$report" <<'PY'
import sys
import xml.etree.ElementTree as ET
skipped = sum(int(suite.get('skipped', 0)) for suite in ET.parse(sys.argv[1]).iter('testsuite'))
if skipped:
    raise SystemExit(f'{skipped} tests were skipped')
PY
uv build
uv run python - <<'PY'
from pathlib import Path
import zipfile
outputs = list(Path('dist').glob('*'))
size = sum(p.stat().st_size for p in outputs if p.is_file())
if size > 100 * 1024 * 1024:
    raise SystemExit('Unexpected package growth: dist exceeds 100 MiB')
for wheel in Path('dist').glob('*.whl'):
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        for migration in Path('migrations').glob('*.sql'):
            if f'economy_flow_rag/migrations/{migration.name}' not in names:
                raise SystemExit(f'Wheel does not include {migration.name}')
        web = Path('src/economy_flow_rag/web')
        for asset in web.rglob('*'):
            member = f'economy_flow_rag/web/{asset.relative_to(web).as_posix()}'
            if asset.is_file() and member not in names:
                raise SystemExit(f'Wheel does not include {member}')
print({'dist_bytes': size, 'wheel_migrations': 'present', 'wheel_web': 'present'})
PY
