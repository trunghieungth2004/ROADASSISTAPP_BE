import boundary from "./data/hcmc_boundary.json";

const POLYGONS: number[][][] = boundary.polygons;

const BOUNDS: number[][] = POLYGONS.map((ring) => {
  let minLat = Number.POSITIVE_INFINITY;
  let minLng = Number.POSITIVE_INFINITY;
  let maxLat = Number.NEGATIVE_INFINITY;
  let maxLng = Number.NEGATIVE_INFINITY;
  for (const [lat, lng] of ring) {
    minLat = Math.min(minLat, lat);
    minLng = Math.min(minLng, lng);
    maxLat = Math.max(maxLat, lat);
    maxLng = Math.max(maxLng, lng);
  }
  return [minLat, minLng, maxLat, maxLng];
});

const pointInRing = (
  lat: number,
  lng: number,
  index: number,
): boolean => {
  const [minLat, minLng, maxLat, maxLng] = BOUNDS[index];
  if (lat < minLat || lat > maxLat || lng < minLng || lng > maxLng) {
    return false;
  }
  const ring = POLYGONS[index];
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [yi, xi] = ring[i];
    const [yj, xj] = ring[j];
    if (
      (yi > lat) !== (yj > lat) &&
      lng < ((xj - xi) * (lat - yi)) / (yj - yi) + xi
    ) {
      inside = !inside;
    }
  }
  return inside;
};

const insideHcmc = (lat: number, lng: number): boolean => {
  if (lat < 10.3 || lat > 11.2 || lng < 106.3 || lng > 107.2) {
    return false;
  }
  for (let index = 0; index < POLYGONS.length; index += 1) {
    if (pointInRing(lat, lng, index)) return true;
  }
  return false;
};

export {insideHcmc};
