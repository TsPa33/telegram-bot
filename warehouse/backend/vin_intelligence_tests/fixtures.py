"""Hand-written fixtures: technical values only (no client data, no catalogue dumps)."""
from app.services.vin_intelligence import evidence as ev
from app.services.vin_intelligence.providers.base import OK, UNAVAILABLE, ProviderInfo, ProviderResult


def attrs(**kw):
    names = {"power_kw": "Power", "power_ps": "Power", "cc": "Capacity_Technical", "fuel": "EngineType",
             "axles": "AxleConfiguration", "platform": "PlatformType", "drive": "DriveType", "code": "EngineCode",
             "fueltype": "FuelType"}
    out = []
    for k, v in kw.items():
        for value in (v if isinstance(v, list) else [v]):
            out.append({"attribute_type": names[k], "display_value": value})
    return out


def daf_candidates():
    rows = []
    for mid, name, kw, ps, axle, platform in [
        (8387, "FT 105.460", 340, 462, "4x2", "Седельный тягач"),
        (8388, "FT 105.410", 300, 408, "4x2", "Седельный тягач"),
        (8389, "FT 105.510", 375, 510, "4x2", "Седельный тягач"),
        (8391, "FA 105.460", 340, 462, "4x2", "Грузовик c бортовой платформой/шасси"),
        (9649, "FTS 105.460, FTR 105.460", 340, 462, "6x2", "Седельный тягач"),
        (22239, "FTP 105.460", 340, 462, "6x2", "Седельный тягач"),
        (9657, "FTT 105.410", 300, 408, "6x4", "Седельный тягач"),
    ]:
        rows.append({"kind": "commercial", "manufacturer_id": 24, "manufacturer": "DAF", "model_id": 5539,
                     "model": "XF 105", "model_interval": "10.2005 - ", "source_modification_id": mid,
                     "modification": name, "construction_interval": "10.2005 - ",
                     "attributes": attrs(power_kw=f"{kw} kW", power_ps=f"{ps} PS", cc="12900 ccm", fuel="Дизель",
                                         axles=axle, platform=platform)})
    return rows


def astra_daf_rows():
    """Rows as the ASTRA SQL returns them (public type-approval data, shortened)."""
    def cfg(key, name, engine, kw, axles, axle_cfg):
        return {"config_key": key, "make": "DAF", "commercial_name": name, "model_family": "xf105",
                "vehicle_kind": "commercial", "body": "tractor", "axles": axles, "wheels": axles * 2,
                "drive": "RWD", "axle_configuration": axle_cfg, "engine_codes": [engine], "fuel": "diesel",
                "electrification": "none", "displacement_cc": 12902, "power_kw": float(kw), "transmissions": ["manual"]}
    rows = []
    for approval, name, engine, kw in [("3DA289", "XF105.410 4x2", "MX300S2", 300), ("3DA215", "XF105.460 4x2", "MX340S2", 340),
                                       ("3DA372", "XF105.460 4x2", "MX340U4", 340), ("3DA216", "XF105.510 4x2", "MX375S2", 375)]:
        for source in ("TAS", "TARGA"):
            rows.append({"mask": "XLRTE4.MS........", "fixed": 8, "strong": True, "approval": approval, "source": source,
                         "data": cfg(approval + "-c", name, engine, kw, 2, "4x2")})
    for approval, name, engine, kw in [("3DA221", "XF105.460 6x2", "MX340S2", 340), ("3DA223", "XF105.510 6x2", "MX375S2", 375)]:
        rows.append({"mask": "XLRT.4.MS........", "fixed": 7, "strong": True, "approval": approval, "source": "TAS",
                     "data": cfg(approval + "-c", name, engine, kw, 3, "6x2")})
    positional = [(5, "E", "axles", "2", 341), (5, "E", "axle_configuration", "4x2", 341), (8, "M", "fuel", "diesel", 133)]
    return rows, positional


def volvo_candidates():
    def car(mid, name, kw, cc, code=None, drive="Привод на все колеса", engine="Бензиновый двигатель", fuel="бензин"):
        return {"kind": "passenger", "manufacturer_id": 120, "manufacturer": "VOLVO", "model_id": 13084,
                "model": "XC90 II (256)", "model_interval": "09.2014 - ", "source_modification_id": mid,
                "modification": name, "construction_interval": "09.2014 - ",
                "attributes": attrs(power_kw=f"{kw} kW", cc=f"{cc} ccm", fuel=engine, fueltype=fuel, drive=drive,
                                    **({"code": code} if code else {}))}
    return [car(107555, "T6 AWD", 235, 1969, "B 4204 T27"), car(107556, "T5 AWD", 187, 1969, "B 4204 T23"),
            car(107557, "D5 AWD", 165, 1969, "D 4204 T11", engine="Дизель", fuel="дизель"),
            car(117609, "T8 Hybrid AWD", 300, 1969, None, engine="Бензиновый двигатель/электродвигатель",
                fuel="Бензин/электричество")]


class FakeProvider:
    def __init__(self, name, observations=(), configurations=(), status=OK, delay=0.0, error=None):
        self.info = ProviderInfo(name, "test", "test", (), "test", True, 0.0)
        self._obs, self._cfg, self._status, self._delay, self._error = list(observations), list(configurations), status, delay, error
        self.calls = 0

    def lookup(self, vin):
        import time
        self.calls += 1
        if self._delay:
            time.sleep(self._delay)
        if self._error:
            raise self._error
        return ProviderResult(self.info.name, self._status, list(self._obs), list(self._cfg))


class FakeCatalogue:
    def __init__(self, candidates, fail=False):
        self.candidates, self.fail = candidates, fail

    def _check(self):
        if self.fail:
            from app.services.vin_intelligence.catalogue import CatalogueUnavailable
            raise CatalogueUnavailable("down")

    def makers(self, name):
        self._check()
        from app.services.vin_intelligence.catalogue import maker_key
        seen = {}
        for c in self.candidates:
            if maker_key(c["manufacturer"]) == maker_key(name):
                seen[(c["kind"], c["manufacturer_id"])] = {"kind": c["kind"], "manufacturer_id": c["manufacturer_id"],
                                                           "manufacturer": c["manufacturer"]}
        return list(seen.values())

    def models(self, kind, manufacturer_id):
        self._check()
        seen = {}
        for c in self.candidates:
            if c["kind"] == kind and c["manufacturer_id"] == manufacturer_id:
                seen[c["model_id"]] = {"id": c["model_id"], "name": c["model"], "construction_interval": c["model_interval"]}
        return list(seen.values())

    def modifications(self, kind, model_id):
        return [{"id": c["source_modification_id"], "name": c["modification"], "construction_interval": c["construction_interval"]}
                for c in self.candidates if c["kind"] == kind and c["model_id"] == model_id]

    def attributes(self, kind, mid):
        return next(c["attributes"] for c in self.candidates if c["source_modification_id"] == mid and c["kind"] == kind)


def obs(field, value, source="nhtsa_vpic_local", kind=ev.DECODER, reliability=60, group=None, **kw):
    return ev.Observation(field, value, source, kind, reliability, group=group or source, **kw)
