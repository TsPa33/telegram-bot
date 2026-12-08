"""PartsBond vehicle data for CarPot: transport -> raw store -> vehicle / tree / parts -> Master mapping -> Warehouse preview.

Nothing here writes to the Warehouse database and nothing opens a network connection while a vehicle card is open:
the Warehouse reads only a catalogue built from responses that are already saved. Licensed data live in a private
directory outside the repository, the repository keeps the code and synthetic tests only.
"""
PROVIDER = "partsbond"
SCHEMA = 1  # grows when the meaning of a normalised field changes: cached responses stay, built catalogues are rebuilt
CONTRACT = "carpot.vehicle_data.preview.v1"


class PartsBondError(RuntimeError):
    """A response or a package that must not be used. The text never contains credentials."""
