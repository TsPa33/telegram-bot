"""CarPot Price Engine 1.0 inside the Warehouse: a market reference for one used part, from the stored price base only.

contract.py, matching.py and pricing.py are the accepted modules of feature/carpot-price-engine (d751b8d1). The queue,
the Windows worker and the external parser are not part of the Warehouse: nothing here opens a network connection or
writes to the database. warehouse.py reads catalogue_offers/prices/paths, which the catalogue import fills.
"""
VERSION = "1.0.0"
