"""An invented vehicle in the documented response shape. No value here comes from a provider."""
import hashlib
import io
import json

from PIL import Image, ImageDraw

VIN = "ZZZDEM0PK2G100001"
MCID = "opaque%3D%3D+/id"
BRAND = "demobrand"


def branch(num, subgroup, level, name, path, has_child, mid="", mark=1):
    return dict(num=num, subgroup=subgroup, level=level, name=name, full_path=path, has_child=has_child, mid=mid, colorvalue=mark)


def part(pnum, pid, label, *, mark=1, quantity="1", remark="", model=""):
    return dict(pnum=pnum, pid=pid, label=label, quantity=quantity, remark=remark, model=model, colorvalue=mark, condition="", isreplace="")


def spot(key, x, y):
    return dict(hsKey=key, hsX=x, hsY=y, maxX=x + 20, maxY=y + 20)


def vin_answer():
    return dict(code=1, data=dict(
        vin=VIN, brandCode=BRAND, mcid=MCID, code="1_2_3", year="2016", full_imglogo="https://bigfiles.007vin.com/demo.png",
        maindata={"type": "D1", "engine": "DEM20", "chassis": "001500", "Production Week": "201615", "Body color": "WHITE", "Body color code": "707",
                  "Interior code": "RA20", "Engine serial number": "SERIAL-1", "turn": "L.H.D", "Partner Group": "Europe", "Transmission": "no signification"},
        new_maindata={}, subdata={"JB05": "HEADLIGHTS, LED headlights", "2C01": "TOWBAR, No towbar", "NP07": "SEATS, 7seat", "ZZ99": "INTERNAL, Plant note"}),
        standard=dict(brand="DEMO", series="D90", displacement="2.0T", fuel_type="gasoline", drive_mode="Four wheel drive",
                      transmission_description="Manual automatic transmission(AT)"))


GROUPS = [dict(num="3", label="electrical system"), dict(num="8", label="body")]
# four levels in one group and two in the other: the depth is not fixed
STRUCTURE = {
    "structure:3:root": [branch("3", "35", 1, "lighting", "35", 1)],
    "structure:3:35:1:35": [branch("3", "35", 2, "front", "35/1", 1)],
    "structure:3:35:2:35/1": [branch("3", "35", 3, "Headlight LED,  L.H.D  $  ,  L.H.D", "35/1/1", 0, "N1"),
                              branch("3", "35", 3, "Headlight halogen", "35/1/2", 0, "N2"),
                              branch("3", "35", 3, "Other market lamp", "35/1/3", 0, "N9", mark=0)],
    "structure:8:root": [branch("8", "83", 1, "Doors", "83", 0, "N3")],
}
NODES = {
    "part:3:35:N1": [[part("1", "900 1001", "Headlight,  Left", remark="Variant code: JB05.;CH 1000-2000"),
                      part("1", "9001011", "Headlight,  Left", remark="Variant code: JB05.;CH 2001-"),
                      part("1", "9001002", "Headlight,  right", remark="Variant code: JB05.")],
                     [part("2", "9001003", "screw", quantity="6"), part("3", "", "note"), part("4", "9001004-A", "Mystery thing", mark=0, quantity="-1")]],
    "part:3:35:N2": [[part("1", "9002001", "Headlight,  Left")]],
    "part:8:83:N3": [[part("1", "9003001", "front door,  Left"), part("1", "9003009", "front door,  Left"),
                      part("2", "9003002", "lock,  Left Front"), part("3", "9003003", "Gizmo holder")]],
}


def node_answer(key, groups):
    mid = key.rsplit(":", 1)[1]
    return dict(code=1, data=dict(mid=mid, part_detail=groups), img=dict(imagePath=f"https://structimgsnew.007vin.com/{mid}.webp", imgPoints=dict(
        imageWidth=1000, imageHeight=500, hotspots=[spot("1", 100, 50), spot("GR-1", 500, 400), spot("1", 990, 490), spot("2", 5000, 10)])))


def package():
    """{name: bytes} exactly like an unpacked download."""
    def dump(value):
        return json.dumps(value, ensure_ascii=False).encode("utf-8-sig")

    files = {"VIN.json": dump(vin_answer()), "MAIN_GROUPS.json": dump(GROUPS)}
    answers = {**{k: dict(code=1, data=rows) for k, rows in STRUCTURE.items()}, **{k: node_answer(k, groups) for k, groups in NODES.items()}}
    for key, answer in answers.items():
        files["responses/" + hashlib.sha256(key.encode()).hexdigest() + ".json"] = dump(answer)
    return files


NAMES = "headlight~35~Основна фара\nscrew~~!fastener\nfront door~83~Двері кузова\nlock~83~Замок дверей\ngizmo holder~~+Тримач демонстраційний\n"
OPTIONS = [dict(code="JB05", group="Освітлення", present=True, name="Світлодіодні фари", fact=None),
           dict(code="2C01", group="Кузов", present=False, name="Фаркоп", fact=None),
           dict(code="NP07", group="Салон", present=True, name="7 місць", fact=("seats", "Кількість місць", "7"))]
NODE_RULES = [("headlight halogen", "JB05", "авто зі світлодіодними фарами")]


def render():
    image = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    ImageDraw.Draw(image).ellipse((50, 20, 149, 79), fill=(200, 30, 30, 255))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def built(root):
    from app.partsbond import archive, catalogue, media, service
    from app.partsbond.master import Evidence, Rules
    from app.partsbond.store import Store, write_atomic

    store = Store(root)
    archive.import_package(store, package())
    rules, evidence = Rules(NAMES), Evidence()
    evidence.add_type("9001002", rules.by_name["Основна фара"], "oracle")
    shown = media.trimmed(render())
    info = media.inspect(shown)
    write_atomic(store.root / "media" / (info["sha256"] + ".webp"), shown)
    data = catalogue.build(store, vin=VIN, rules=rules, evidence=evidence, options=OPTIONS, node_rules=NODE_RULES,
                           names=dict(terms={"screw": "Гвинт"}, nodes={"Headlight  LED": "Світлодіодна фара", "lighting": "Освітлення"}),
                           image=dict(original=media.inspect(render()), shown=info, licence="not_confirmed"))
    service.save(root, data)
    return data
