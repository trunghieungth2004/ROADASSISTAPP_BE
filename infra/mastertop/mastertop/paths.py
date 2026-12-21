import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
INFRA_ROOT = REPO_ROOT / "infra"

MODULE_PATHS = [
    INFRA_ROOT,
    INFRA_ROOT / "radio" / "tools" / "radiotop",
    INFRA_ROOT / "valhalla" / "tools" / "routetop",
    INFRA_ROOT / "valhalla" / "tools",
    INFRA_ROOT / "fan" / "fantop",
    INFRA_ROOT / "watch-tiles" / "tools" / "watchtop",
]

for module_path in reversed(MODULE_PATHS):
    value = str(module_path)
    if value not in sys.path:
        sys.path.insert(0, value)
