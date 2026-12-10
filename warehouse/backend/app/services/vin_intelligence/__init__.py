"""CarPot VIN Intelligence 1.0 — free-only, evidence-based vehicle identification.

Stable, versioned contract: VIN -> evidence + Oracle candidates + resolution status
-> user-validated Oracle modification -> the existing dismantling-plan entrypoint.

The package never calls a paid provider (see ``paid_guard``) and never creates a
vehicle, a plan or a stock movement by itself.
"""

CONTRACT_VERSION = "vin-intelligence/1.0"
