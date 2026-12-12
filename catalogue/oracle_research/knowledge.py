"""Verified structural knowledge about td1q2018 (TecDoc 1Q2018 MySQL copy).

Every relation here is either *source-defined* (documented TecDoc key, verified
by index and live probe on 2026-12-11) or explicitly marked *potential*.
Numeric equality between different ID spaces is never treated as a relation.
"""
from __future__ import annotations

# Linkage types observed in article_links (SELECT DISTINCT linkagetypeid, loose
# index scan, 2026-12-11) and the ID space of article_links.linkageid.
LINKAGE_TYPES = {
    2: dict(target="passanger_cars.id", kind="passenger", status="verified",
            evidence="type-2 linkageid = passanger_cars.id; used by CarPot audit since stage 7"),
    16: dict(target="commercial_vehicles.id", kind="commercial", status="verified",
             evidence="TecDoc key table 271 'CV-Type-No'; stage-13 linkage probe"),
    14: dict(target="engines.id", kind="engine", status="verified",
             evidence="sample linkageids 2054/2081/8260 resolve to engines (OM 602.942, M 102.979, OM 446.932)"),
    19: dict(target="axles.id", kind="axle", status="verified",
             evidence="sample linkageids 4396/4443/4444 resolve to axles (HT2/1S-3,7, AL0/11CS-1,45T)"),
    777: dict(target="motorbikes.id", kind="motorbike", status="verified",
              evidence="sample linkageids 101181-101183 resolve to motorbikes (FZ 8, FJR 1300 A, MT-03)"),
    7: dict(target="CV manufacturer-assigned ID (article_li 'CVManufacturer')", kind="cv_manufacturer",
            status="separate_id_space",
            evidence="TecDoc key table 271 'ManID-No'; numeric coincidence with commercial_vehicles.id is NOT a relation"),
    13: dict(target="none (linkageid = 0)", kind="generic", status="generic_link",
             evidence="sample rows carry linkageid 0; universal/generic article assignment"),
}

ARTICLE_LI_TYPES = ["Axle", "CommercialVehicle", "CVManufacturer", "Engine", "Motorbike", "PassengerCar"]

# Catalogue sources per object kind.
SOURCES = {
    "passenger": dict(object_table="passanger_cars", pds="passanger_car_pds", pds_key="passangercarid",
                      linkage_type=2, attributes=("passanger_car_attributes", "passangercarid"),
                      trees=("passanger_car_trees", "passangercarid"), qsi=("passanger_car_qsi", "passangercarid"),
                      prd_subset="passanger_car_prd", maker="model"),
    "commercial": dict(object_table="commercial_vehicles", pds="commercial_vehicle_pds", pds_key="commertialvehicleid",
                       linkage_type=16, attributes=("commercial_vehicle_attributes", "commercialvehicleid"),
                       trees=("commercial_vehicle_trees", "commercialvehicleid"),
                       qsi=("commercial_vehicle_qsi", "commercialvehicleid"),
                       prd_subset="commercial_vehicle_prd", maker="model"),
    "engine": dict(object_table="engines", pds="engine_pds", pds_key="engineid", linkage_type=14,
                   attributes=("engine_attributes", "engineid"), trees=("engine_trees", "engineid"),
                   qsi=None, prd_subset="engine_prd", maker="direct"),
    "axle": dict(object_table="axles", pds="axle_pds", pds_key="axleid", linkage_type=19,
                 attributes=("axle_attributes", "axleid"), trees=("axle_trees", "axleid"),
                 qsi=None, prd_subset="axle_prd", maker="model"),
    "motorbike": dict(object_table="motorbikes", pds="motorbike_pds", pds_key="motorbikeid", linkage_type=777,
                      attributes=("motorbike_attributes", "motorbikeid"), trees=("motorbike_trees", "motorbikeid"),
                      qsi=("motorbike_qsi", "motorbikeid"), prd_subset="motorbike_prd", maker="model"),
}

# Component maps: vehicle -> sub-object (source-defined join tables).
COMPONENTS = {
    "passenger": [dict(table="passanger_car_engines", key="id", target_key="engineid", kind="engine")],
    "commercial": [dict(table="commercial_vehicle_engines", key="id", target_key="engineid", kind="engine"),
                   dict(table="commercial_vehicle_axles", key="id", target_key="axleid", kind="axle"),
                   dict(table="commercial_driver_cabs", key="id", target_key="drivercabid", kind="driver_cab"),
                   dict(table="commercial_vehicle_sub_types", key="id", target_key="subtypeid", kind="sub_type")],
}

# Tables the current CarPot Oracle path reads (grants of carpot_catalogue_ro).
USED_BY_CARPOT = frozenset("""article_cross article_links article_oe commercial_vehicle_attributes
commercial_vehicle_pds commercial_vehicles manufacturers models passanger_car_attributes
passanger_car_pds passanger_cars prd suppliers""".split())

DOMAINS = {
    "vehicle_identity": "manufacturers models passanger_cars commercial_vehicles engines axles motorbikes manufacturers_of_new_linkages",
    "vehicle_attributes": "passanger_car_attributes commercial_vehicle_attributes engine_attributes axle_attributes motorbike_attributes",
    "vehicle_components": "passanger_car_engines commercial_vehicle_engines commercial_vehicle_axles commercial_driver_cabs commercial_vehicle_sub_types",
    "part_type_assignment_pds": "passanger_car_pds commercial_vehicle_pds engine_pds axle_pds motorbike_pds",
    "part_type_names_prd": "prd passanger_car_prd commercial_vehicle_prd engine_prd axle_prd motorbike_prd",
    "category_trees": "passanger_car_trees commercial_vehicle_trees engine_trees axle_trees motorbike_trees",
    "quick_start_groups": "passanger_car_qsi commercial_vehicle_qsi motorbike_qsi",
    "article_linkage": "article_links article_li",
    "oem_cross_reference": "article_oe article_cross",
    "article_master": "articles article_numbers article_prd article_attributes article_inf article_images article_ean article_parts article_acc article_nn article_rn article_un",
    "suppliers": "suppliers supplier_details suppliers_with_nv_articles suppliers_with_nv_linkages",
    "reference": "countries country_groups languages",
}
TABLE_DOMAIN = {t: d for d, ts in DOMAINS.items() for t in ts.split()}

# Source-defined relations (child.column -> parent.column) with the index that
# makes the join usable on the working database.
RELATIONS = [
    ("models.manufacturerid", "manufacturers.id", "source", "models.manufacturerid"),
    ("passanger_cars.modelid", "models.id", "source", "passanger_cars.modelid"),
    ("commercial_vehicles.modelid", "models.id", "source", "commercial_vehicles.modelid"),
    ("axles.modelid", "models.id", "source", "axles.modelid"),
    ("motorbikes.modelid", "models.id", "source", "motorbikes.modelid"),
    ("engines.manufacturerid", "manufacturers.id", "source", "engines.manufacturerid"),
    ("passanger_car_pds.passangercarid", "passanger_cars.id", "source", "passanger_car_pds.PRIMARY"),
    ("commercial_vehicle_pds.commertialvehicleid", "commercial_vehicles.id", "source", "commercial_vehicle_pds.PRIMARY"),
    ("engine_pds.engineid", "engines.id", "source", "engine_pds.PRIMARY"),
    ("axle_pds.axleid", "axles.id", "source", "axle_pds.PRIMARY"),
    ("motorbike_pds.motorbikeid", "motorbikes.id", "source", "motorbike_pds.PRIMARY"),
    ("*_pds.productid", "prd.id", "source", "prd.PRIMARY"),
    ("*_pds.nodeid", "*_trees.id", "source", "*_trees.id"),
    ("*_pds.supplierid", "suppliers.id", "source", "suppliers.PRIMARY"),
    ("passanger_car_attributes.passangercarid", "passanger_cars.id", "source", "passanger_car_attributes.passangercarid"),
    ("passanger_car_engines.id", "passanger_cars.id", "source", "passanger_car_engines.id"),
    ("passanger_car_engines.engineid", "engines.id", "source", "passanger_car_engines.engineid"),
    ("commercial_vehicle_engines.id", "commercial_vehicles.id", "source", "commercial_vehicle_engines.id"),
    ("commercial_vehicle_axles.id", "commercial_vehicles.id", "source", "commercial_vehicle_axles.id"),
    ("commercial_vehicle_axles.axleid", "axles.id", "source", "commercial_vehicle_axles.axleid"),
    ("commercial_driver_cabs.id", "commercial_vehicles.id", "source", "commercial_driver_cabs.id"),
    ("article_links.(linkagetypeid,linkageid)", "vehicle/engine/axle/motorbike id by LINKAGE_TYPES", "source", "article_links.linkageid"),
    ("article_links.(supplierid,datasupplierarticlenumber)", "articles.(supplierId,DataSupplierArticleNumber)", "source", "articles.PRIMARY"),
    ("article_links.productid", "prd.id", "source", "article_links.productid"),
    ("article_oe.(supplierid,datasupplierarticlenumber)", "articles.(supplierId,DataSupplierArticleNumber)", "source", "article_oe.supplierid"),
    ("article_oe.manufacturerId", "manufacturers.id", "source", "article_oe.manufacturerId"),
    ("article_cross.(SupplierId,PartsDataSupplierArticleNumber)", "articles", "source", "article_cross.SupplierId"),
    ("article_cross.OENbr", "article_oe.OENbr (OE number space)", "source", "article_cross.OENbr"),
    ("article_prd.(supplierid,datasupplierarticlenumber)", "articles", "source", "article_prd.PRIMARY"),
    ("article_prd.productId", "prd.id", "source", "none (no productId index)"),
    ("article_li.(linkageTypeId,linkageId)", "vehicle ids by ARTICLE_LI_TYPES", "source_unindexed",
     "none: article_li has no linkageId index, vehicle-side lookups would scan 222M rows"),
    ("article_parts.(PartsSupplierId,PartsDataSupplierArticleNumber)", "articles (kit components)", "source", "article_parts.supplierId"),
    ("article_nn/article_rn", "articles (new number / replacement)", "source", "article_nn.supplierid"),
]

# Product-name tables: the vehicle-kind prd tables are strict subsets of prd
# with identical descriptions (verified: 2166/2166, 1529/1529, 501/501, 113/113).
PRD_SUBSETS_VERIFIED = True


def describe_linkage(linkage_type: int) -> dict:
    info = LINKAGE_TYPES.get(linkage_type)
    return dict(linkage_type=linkage_type, **info) if info else dict(
        linkage_type=linkage_type, target="unknown", status="unverified",
        evidence="not observed in article_links on 2026-12-11")
