import re

from .geocode import normalise

EXTERNAL_REGION_CUES = (
    "cau thang long",
    "cau thanh tri",
    "cau chuong duong",
    "cau vinh tuy",
    "cau long bien",
    "cau nhat tan",
    "san bay noi bai",
    "noi bai",
    "song hong",
    "thu do ha noi",
    "cao toc ha noi lang son",
    "ha noi lang son",
    "dam quang trung",
    "co linh",
    "thach ban",
    "xa dan",
    "linh nam",
    "bo son",
    "vanh dai hai phay nam",
    "vanh dai 2 5",
    "ha dong",
    "thong nhat dong nai",
    "cau thuong dinh",
    "duong hai cham nam",
    "duong hai phay nam",
)
OUTSIDE_ADMIN_AREAS = (
    "an giang",
    "bac giang",
    "bac kan",
    "bac lieu",
    "bac ninh",
    "ben tre",
    "binh dinh",
    "binh phuoc",
    "binh thuan",
    "ca mau",
    "cao bang",
    "can tho",
    "da nang",
    "dak lak",
    "dak nong",
    "dien bien",
    "dong nai",
    "dong thap",
    "gia lai",
    "ha giang",
    "ha nam",
    "ha noi",
    "ha tinh",
    "hai duong",
    "hai phong",
    "hau giang",
    "hoa binh",
    "hung yen",
    "hue",
    "khanh hoa",
    "kien giang",
    "kon tum",
    "lai chau",
    "lam dong",
    "lang son",
    "lao cai",
    "long an",
    "nam dinh",
    "nghe an",
    "ninh binh",
    "ninh thuan",
    "phu tho",
    "phu yen",
    "quang binh",
    "quang nam",
    "quang ngai",
    "quang ninh",
    "quang tri",
    "soc trang",
    "son la",
    "tay ninh",
    "thai binh",
    "thai nguyen",
    "thanh hoa",
    "thua thien hue",
    "tien giang",
    "tra vinh",
    "tuyen quang",
    "vinh long",
    "vinh phuc",
    "yen bai",
)
HA_NOI_LOCALITY = re.compile(
    r"\b(?:tai|o|khu vuc|thu do|thanh pho|huong ve|huong di ve|"
    r"huong den|huong toi|huong vao|di den|di ve|tu) ha noi\b"
)
OUTSIDE_ADMIN_PATTERN = re.compile(
    r"\b(?:tinh|thanh pho)\s+(?:" +
    "|".join(OUTSIDE_ADMIN_AREAS) +
    r")\b"
)
ROAD_LIKE_KINDS = {"road", "bridge", "tunnel", "junction", "street"}
DIRECTIONAL_PREFIXES = (
    "di ",
    "den ",
    "huong di ",
    "huong ve ",
    "huong den ",
    "huong toi ",
    "huong vao ",
    "huong ra ",
    "loi vao ",
    "loi ra ",
    "duong vao ",
    "duong ra ",
)
DIRECTIONAL_ALLOW_PREFIXES = ("di tich ", "di chi ")
NON_LOCATION_LABELS = {
    "duong quan ly",
    "duong trung tam",
    "duong van hanh",
    "duong ven song",
    "duong dan tri",
    "duong chua",
    "duong lien",
    "duong noi bo",
    "duong vao",
    "duong ra",
    "loi vao",
    "loi ra",
}


def outside_region_cues(value: str) -> list[str]:
    text = re.sub(r"\bbinh ha dong\b", " ", normalise(value))
    padded = f" {text} "
    cues = [
        cue for cue in EXTERNAL_REGION_CUES
        if f" {cue} " in padded
    ]
    if HA_NOI_LOCALITY.search(text):
        cues.append("ha noi")
    if OUTSIDE_ADMIN_PATTERN.search(text):
        cues.append("ngoai tinh")
    return cues


def outside_region_cue(value: str | None) -> str | None:
    cues = outside_region_cues(value or "")
    return cues[0] if cues else None


def is_directional_label(label: str | None) -> bool:
    text = normalise(label or "")
    if not text:
        return False
    if text.startswith(DIRECTIONAL_ALLOW_PREFIXES):
        return False
    return any(
        text == prefix.strip() or text.startswith(prefix)
        for prefix in DIRECTIONAL_PREFIXES
    )


def is_non_location_label(
    label: str | None,
    kind: str | None = "",
    manual: bool = False,
) -> bool:
    if manual:
        return False
    key = normalise(label or "")
    if not key:
        return False
    if key in NON_LOCATION_LABELS:
        return True
    kind_value = str(kind or "").strip().lower()
    if (not kind_value or kind_value in ROAD_LIKE_KINDS) and (
        is_directional_label(label)
    ):
        return True
    return False
