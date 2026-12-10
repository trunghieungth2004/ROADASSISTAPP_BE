import {
  intersectionBetween,
  nearestIntersection,
  nearestSegment,
  nearestSegmentAnywhere,
  roadIndexFor,
  roadKey,
  segmentBetween,
  segmentIndexSize,
} from "../../../service/radio/segmentIndex";

describe("segmentIndex", () => {
  it("loads the HCMC segment index", () => {
    const size = segmentIndexSize();
    expect(size.roads).toBeGreaterThan(1000);
    expect(size.intersections).toBeGreaterThan(1000);
    expect(size.segments).toBeGreaterThan(1000);
  });

  it("normalises road prefixes", () => {
    expect(roadKey("Đường Lũy Bán Bích")).toBe("luy ban bich");
    expect(roadKey("Ngã tư Hàng Xanh")).toBe("hang xanh");
    expect(roadKey("Quốc lộ 1")).toBe("quoc lo 1");
  });

  it("finds the Lũy Bán Bích and Âu Cơ crossing", () => {
    const road = roadIndexFor("Lũy Bán Bích");
    const cross = roadIndexFor("Âu Cơ");
    expect(road).toBeDefined();
    expect(cross).toBeDefined();
    const point = intersectionBetween([road as number, cross as number]);
    expect(point).not.toBeNull();
    expect(point?.lat).toBeCloseTo(10.7958, 2);
    expect(point?.lng).toBeCloseTo(106.6383, 2);
  });

  it("finds the nearest intersection on a road", () => {
    const road = roadIndexFor("Trường Chinh");
    expect(road).toBeDefined();
    const point = nearestIntersection(
      [road as number],
      10.8203,
      106.6306,
      300,
    );
    expect(point).not.toBeNull();
    expect(point?.distance).toBeLessThan(300);
  });

  it("finds the segment between two crossing points", () => {
    const road = roadIndexFor("Lũy Bán Bích") as number;
    const segment = segmentBetween(
      [road],
      {lat: 10.77141, lng: 106.63198},
      {lat: 10.77263, lng: 106.63218},
      60,
    );
    expect(segment).not.toBeNull();
    expect(segment?.lat).toBeCloseTo(10.77213, 3);
    expect(segment?.lng).toBeCloseTo(106.63209, 3);
    expect(segment?.length).toBeCloseTo(137.8, 1);
  });

  it("finds the nearest segment on a road", () => {
    const road = roadIndexFor("Trường Chinh") as number;
    const segment = nearestSegment([road], 10.8203, 106.6306, 800);
    expect(segment).not.toBeNull();
    expect(segment?.distance).toBeLessThan(800);
  });

  it("chooses the nearest shared crossing when a pair crosses twice", () => {
    const road = roadIndexFor("Đặng Văn Bi") as number;
    const cross = roadIndexFor("Số 9") as number;
    const first = intersectionBetween(
      [road, cross],
      {lat: 10.84606, lng: 106.76135},
    );
    expect(first?.lat).toBeCloseTo(10.84606, 3);
    expect(first?.lng).toBeCloseTo(106.76135, 3);
    const second = intersectionBetween(
      [road, cross],
      {lat: 10.84838, lng: 106.75949},
    );
    expect(second?.lat).toBeCloseTo(10.84838, 3);
    expect(second?.lng).toBeCloseTo(106.75949, 3);
  });

  it("returns null for roads that do not cross", () => {
    const road = roadIndexFor("Lũy Bán Bích") as number;
    const cross = roadIndexFor("Nguyễn Tất Thành") as number;
    expect(intersectionBetween([road, cross])).toBeNull();
  });

  it("finds the nearest segment anywhere", () => {
    const nearest = nearestSegmentAnywhere(10.783065, 106.635025, 500);
    expect(nearest).not.toBeNull();
    expect(nearest?.segmentId).toContain("#");
    expect(nearest?.road).toBeTruthy();
  });
});
