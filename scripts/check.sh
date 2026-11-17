#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
uv sync --frozen
uv run ruff check src tests scripts/smoke_live.py
uv run ruff format --check src tests scripts/smoke_live.py
uv run mypy src/stock_rag
uv run basedpyright
uv run pytest -q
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
        if not any(name.endswith('migrations/001_reports.sql') for name in names):
            raise SystemExit('Wheel does not include SQL migrations')
print({'dist_bytes': size, 'wheel_migrations': 'present'})
PY
