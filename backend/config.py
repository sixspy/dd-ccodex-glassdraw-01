from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = os.environ.get("GLASSDRAW_DB", str(ROOT / "data" / "glassdraw.db"))
SEED_PATH = ROOT / "fixtures" / "seed.json"
API_VERSION = "v1"
DEFAULT_PORT = 13411

# 炉温开次达线门槛（℃）：实测炉温低于此线禁止开立拉管机次（gd_f01 主链路）
FURNACE_MIN_CELSIUS = 1180.0