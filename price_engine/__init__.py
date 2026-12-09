"""CarPot Price Engine: market price reference for one used part on request.

Independent of the Warehouse application: no database, VIN, stock or selling-price access. It reuses two existing
components without changing them: the part classifier in warehouse/backend and the Aleto parser of Catalogue
Studio (vendor/local_aleto).
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT.parent / "warehouse" / "backend"
if str(BACKEND) not in sys.path:
    sys.path.append(str(BACKEND))

VERSION = "1.0.0"
