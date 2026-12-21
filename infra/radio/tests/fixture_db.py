from app.geocode import normalise
from app.geodb import (
    connect,
    create_schema,
    create_spatial_indexes,
    finalize_database,
    insert_admin_areas,
    insert_anchor,
    insert_intersection,
    insert_road,
)


def polygon(min_lat, min_lng, max_lat, max_lng):
    return {
        "type": "Polygon",
        "coordinates": [[
            [min_lng, min_lat],
            [max_lng, min_lat],
            [max_lng, max_lat],
            [min_lng, max_lat],
            [min_lng, min_lat],
        ]],
    }


def sample_admin_data():
    return {
        "version": "fixture-admin-v1",
        "scope": "VNM.032",
        "sources": [{"name": "fixture", "license": "test"}],
        "areas": [
            {
                "code": "VNM.032",
                "level": 1,
                "name": "TP. Hồ Chí Minh",
                "current": True,
                "historical": False,
                "source": "fixture",
                "aliases": ["TP.HCM", "Hồ Chí Minh"],
                "geometry": polygon(10.0, 106.0, 11.0, 107.0),
            },
            {
                "code": "VNM.032.001",
                "level": 2,
                "name": "Bến Thành",
                "parent": "VNM.032",
                "current": True,
                "historical": False,
                "source": "fixture",
                "aliases": ["Bến Thành"],
                "geometry": polygon(10.0, 106.0, 10.5, 106.5),
            },
            {
                "code": "VNM.032.002",
                "level": 2,
                "name": "Thủ Dầu Một",
                "parent": "VNM.032",
                "current": True,
                "historical": False,
                "source": "fixture",
                "aliases": ["Thủ Dầu Một"],
                "geometry": polygon(10.5, 106.0, 11.0, 107.0),
            },
            {
                "code": "HIST.VNM.SG",
                "level": 1,
                "name": "TP. Hồ Chí Minh (trước sáp nhập)",
                "current": False,
                "historical": True,
                "validTo": "2025-06-30",
                "source": "fixture",
                "aliases": ["TP. Hồ Chí Minh cũ", "Sài Gòn"],
                "geometry": polygon(10.0, 106.0, 10.5, 106.5),
            },
            {
                "code": "HIST.VNM.BD",
                "level": 1,
                "name": "Bình Dương (trước sáp nhập)",
                "current": False,
                "historical": True,
                "validTo": "2025-06-30",
                "source": "fixture",
                "aliases": ["Bình Dương", "Tỉnh Bình Dương"],
                "geometry": polygon(10.5, 106.0, 11.0, 107.0),
            },
            {
                "code": "HIST.VNM.BRVT",
                "level": 1,
                "name": "Bà Rịa–Vũng Tàu (trước sáp nhập)",
                "current": False,
                "historical": True,
                "validTo": "2025-06-30",
                "source": "fixture",
                "aliases": ["Bà Rịa–Vũng Tàu", "Vũng Tàu"],
                "geometry": polygon(10.0, 106.5, 10.5, 107.0),
            },
        ],
    }


def add_component_admin(connection, component_id, codes):
    for code in codes:
        row = connection.execute(
            "SELECT id FROM admin_areas WHERE code = ?",
            (code,),
        ).fetchone()
        if row is None:
            continue
        connection.execute(
            """
            INSERT OR IGNORE INTO road_component_admin_areas (
                component_id, admin_area_id, relation
            ) VALUES (?, ?, 'test')
            """,
            (component_id, int(row["id"])),
        )


def insert_fixture_road(
    connection,
    code_to_id,
    name,
    kind,
    scope_code,
    components,
    aliases=None,
    generic=False,
    ambiguous=False,
    manual=False,
    traffic_relevant=True,
):
    normalized = None
    from app.geocode import normalise

    normalized = normalise(name)
    components_payload = []
    for component in components:
        points = component.get("points") or []
        representative = component.get("representative") or points[0]
        primary_code = component.get("primary_admin_code")
        components_payload.append({
            "points": points,
            "point": points[0] if len(points) == 1 else None,
            "representative_lat": representative[0],
            "representative_lng": representative[1],
            "primary_admin_area_id": code_to_id.get(primary_code),
            "length_m": component.get("length_m", 0.0),
            "point_count": len(points),
        })
    road_id, component_ids = insert_road(
        connection,
        {
            "name": name,
            "normalized_name": normalized,
            "base_name": normalized,
            "kind": kind,
            "priority": 70,
            "generic": generic,
            "ambiguous": ambiguous,
            "manual": manual,
            "in_hcmc": True,
            "admin_area_id": code_to_id.get(scope_code),
            "aliases": aliases or [name],
            "component_span_meters": 0.0,
            "traffic_relevant": traffic_relevant,
            "highway_class": "residential" if traffic_relevant else "footway",
        },
        components_payload,
    )
    for component, component_id in zip(components, component_ids):
        add_component_admin(
            connection,
            component_id,
            component.get("admin_codes") or [scope_code],
        )
    return road_id, component_ids


def build_fixture_db(path, include_ineligible=True):
    admin_data = sample_admin_data()
    connection = connect(path, readonly=False)
    create_schema(connection)
    code_to_id = insert_admin_areas(connection, admin_data)
    sg = "HIST.VNM.SG"
    bd = "HIST.VNM.BD"
    merged = "VNM.032"
    inserted = {}
    inserted["truong_chinh"] = insert_fixture_road(
        connection,
        code_to_id,
        "Trường Chinh",
        "road",
        sg,
        [{
            "points": [
                (10.2, 106.1),
                (10.2, 106.2),
                (10.2, 106.3),
                (10.2, 106.4),
            ],
            "representative": (10.2, 106.25),
            "primary_admin_code": "VNM.032.001",
            "admin_codes": [merged, "VNM.032.001", sg],
            "length_m": 32000.0,
        }],
        aliases=["Trường Chinh", "truong chinh"],
    )
    inserted["tay_thanh"] = insert_fixture_road(
        connection,
        code_to_id,
        "Tây Thạnh",
        "road",
        sg,
        [{
            "points": [(10.15, 106.2), (10.25, 106.2)],
            "representative": (10.2, 106.2),
            "primary_admin_code": "VNM.032.001",
            "admin_codes": [merged, "VNM.032.001", sg],
            "length_m": 11000.0,
        }],
        aliases=["Tây Thạnh", "tay thanh"],
    )
    inserted["an_suong"] = insert_fixture_road(
        connection,
        code_to_id,
        "An Sương",
        "road",
        sg,
        [{
            "points": [(10.15, 106.3), (10.25, 106.3)],
            "representative": (10.2, 106.3),
            "primary_admin_code": "VNM.032.001",
            "admin_codes": [merged, "VNM.032.001", sg],
            "length_m": 11000.0,
        }],
        aliases=["An Sương", "an suong"],
    )
    insert_intersection(
        connection,
        {
            "osm_node_id": 1,
            "name": None,
            "lat": 10.2,
            "lng": 106.2,
            "kind": "junction",
            "primary_admin_area_id": code_to_id["VNM.032.001"],
            "historical_admin_area_id": code_to_id[sg],
        },
        ("truong chinh", "tay thanh"),
    )
    insert_intersection(
        connection,
        {
            "osm_node_id": 2,
            "name": None,
            "lat": 10.2,
            "lng": 106.3,
            "kind": "junction",
            "primary_admin_area_id": code_to_id["VNM.032.001"],
            "historical_admin_area_id": code_to_id[sg],
        },
        ("truong chinh", "an suong"),
    )
    inserted["cong_hoa"] = insert_fixture_road(
        connection,
        code_to_id,
        "Cộng Hòa",
        "road",
        sg,
        [{
            "points": [
                (10.4, 106.1),
                (10.4, 106.2),
                (10.4, 106.3),
                (10.4, 106.4),
                (10.4, 106.5),
            ],
            "representative": (10.4, 106.3),
            "primary_admin_code": "VNM.032.001",
            "admin_codes": [merged, "VNM.032.001", sg],
            "length_m": 40000.0,
        }],
        aliases=["Cộng Hòa", "cong hoa"],
    )
    inserted["cau_phu_cuong"] = insert_fixture_road(
        connection,
        code_to_id,
        "Cầu Phú Cường",
        "bridge",
        bd,
        [{
            "points": [(10.8, 106.4), (10.801, 106.401)],
            "representative": (10.8005, 106.4005),
            "primary_admin_code": "VNM.032.002",
            "admin_codes": [merged, "VNM.032.002", bd],
            "length_m": 150.0,
        }],
        aliases=["Cầu Phú Cường", "cau phu cuong"],
    )
    sg_cm_id, _ = insert_fixture_road(
        connection,
        code_to_id,
        "Cách Mạng Tháng Tám",
        "road",
        sg,
        [{
            "points": [(10.3, 106.1), (10.3, 106.15), (10.3, 106.2)],
            "representative": (10.3, 106.15),
            "primary_admin_code": "VNM.032.001",
            "admin_codes": [merged, "VNM.032.001", sg],
            "length_m": 11000.0,
        }],
        aliases=["Cách Mạng Tháng Tám", "cach mang thang tam"],
        ambiguous=True,
    )
    bd_cm_id, _ = insert_fixture_road(
        connection,
        code_to_id,
        "Cách Mạng Tháng Tám",
        "road",
        bd,
        [{
            "points": [(10.8, 106.4), (10.8, 106.5)],
            "representative": (10.8, 106.45),
            "primary_admin_code": "VNM.032.002",
            "admin_codes": [merged, "VNM.032.002", bd],
            "length_m": 11000.0,
        }],
        aliases=["Cách Mạng Tháng Tám", "cach mang thang tam"],
        ambiguous=True,
    )
    inserted["cach_mang_sg"] = (sg_cm_id, None)
    inserted["cach_mang_bd"] = (bd_cm_id, None)
    inserted["hai_nhanh"] = insert_fixture_road(
        connection,
        code_to_id,
        "Đường Hai Nhánh",
        "road",
        sg,
        [
            {
                "points": [(10.1, 106.1), (10.1, 106.101)],
                "representative": (10.1, 106.1005),
                "primary_admin_code": "VNM.032.001",
                "admin_codes": [merged, "VNM.032.001", sg],
                "length_m": 110.0,
            },
            {
                "points": [(10.1, 106.104), (10.1, 106.105)],
                "representative": (10.1, 106.1045),
                "primary_admin_code": "VNM.032.001",
                "admin_codes": [merged, "VNM.032.001", sg],
                "length_m": 110.0,
            },
        ],
        aliases=["Đường Hai Nhánh", "duong hai nhanh"],
        ambiguous=True,
    )
    inserted["duong_a"] = insert_fixture_road(
        connection,
        code_to_id,
        "Đường A",
        "road",
        sg,
        [
            {
                "points": [(10.05, 106.05), (10.05, 106.06)],
                "representative": (10.05, 106.055),
                "primary_admin_code": "VNM.032.001",
                "admin_codes": [merged, "VNM.032.001", sg],
                "length_m": 1000.0,
            },
            {
                "points": [(10.45, 106.45), (10.45, 106.46)],
                "representative": (10.45, 106.455),
                "primary_admin_code": "VNM.032.001",
                "admin_codes": [merged, "VNM.032.001", sg],
                "length_m": 1000.0,
            },
        ],
        aliases=["Đường A", "duong a"],
        generic=True,
        ambiguous=True,
    )
    insert_anchor(
        connection,
        {
            "name": "Chợ Bến Thành",
            "normalized_name": "cho ben thanh",
            "kind": "landmark",
            "priority": 50,
            "lat": 10.3,
            "lng": 106.15,
            "aliases": ["Chợ Bến Thành", "cho ben thanh"],
            "in_hcmc": True,
            "primary_admin_area_id": code_to_id["VNM.032.001"],
            "historical_admin_area_id": code_to_id[sg],
        },
    )
    insert_anchor(
        connection,
        {
            "name": "Thủ Dầu Một",
            "normalized_name": "thu dau mot",
            "kind": "ward",
            "priority": 60,
            "lat": 10.8,
            "lng": 106.45,
            "aliases": ["Thủ Dầu Một", "thu dau mot"],
            "in_hcmc": True,
            "primary_admin_area_id": code_to_id["VNM.032.002"],
            "historical_admin_area_id": code_to_id[bd],
        },
    )
    for scope, lat, lng, node_id, primary_code in (
        (sg, 10.25, 106.25, 4, "VNM.032.001"),
        (bd, 10.75, 106.75, 5, "VNM.032.002"),
    ):
        for road_name in ("Đường Một", "Đường Hai"):
            insert_fixture_road(
                connection,
                code_to_id,
                road_name,
                "road",
                scope,
                [{
                    "points": [(lat, lng - 0.01), (lat, lng + 0.01)],
                    "representative": (lat, lng),
                    "primary_admin_code": primary_code,
                    "admin_codes": [merged, primary_code, scope],
                    "length_m": 100.0,
                }],
                aliases=[road_name, normalise(road_name)],
            )
        insert_intersection(
            connection,
            {
                "osm_node_id": node_id,
                "name": f"{normalise('Đường Một')} {normalise('Đường Hai')}",
                "lat": lat,
                "lng": lng,
                "kind": "junction",
                "primary_admin_area_id": code_to_id[primary_code],
                "historical_admin_area_id": code_to_id[scope],
            },
            ("duong mot", "duong hai"),
        )
    if include_ineligible:
        insert_fixture_road(
            connection,
            code_to_id,
            "Cầu Đi Bộ",
            "bridge",
            sg,
            [{
                "points": [(10.31, 106.11), (10.311, 106.111)],
                "representative": (10.3105, 106.1105),
                "primary_admin_code": "VNM.032.001",
                "admin_codes": [merged, "VNM.032.001", sg],
                "length_m": 50.0,
            }],
            aliases=["Cầu Đi Bộ", "cau di bo"],
            traffic_relevant=False,
        )
    insert_intersection(
        connection,
        {
            "osm_node_id": 3,
            "name": "Ngã tư Hàng Xanh",
            "lat": 10.2,
            "lng": 106.25,
            "kind": "junction",
            "primary_admin_area_id": code_to_id["VNM.032.001"],
            "historical_admin_area_id": code_to_id[sg],
        },
        ("truong chinh",),
    )
    connection.commit()
    create_spatial_indexes(connection)
    finalize_database(
        connection,
        {
            "built_at": "2026-12-18T00:00:00+00:00",
            "admin_version": admin_data["version"],
            "scope": "VNM.032",
        },
    )
    connection.commit()
    connection.close()
    return inserted
