import type {LatLng} from "../../utils/valhalla";

interface TollGeometry {
  type: "LineString";
  coordinates: Array<[number, number]>;
}

interface TollStation {
  id?: string;
  name: string;
  address?: string;
  type?: "entry" | "exit" | "unknown";
  price: number;
  lat?: number;
  lng?: number;
}

interface TollQuote {
  applicable: boolean;
  currency: "VND";
  total: number;
  estimated: boolean;
  source: "vietmap" | "tolltally" | "policy";
  fetchedAt: string;
  stations: TollStation[];
  warning?: string;
  reason?: string;
}

interface TollVehicle {
  kind: "car" | "truck" | "container";
  capacityKg?: number;
  containerFeet?: number;
}

interface TollProvider {
  quoteByOd(points: LatLng[], vehicle: TollVehicle): Promise<TollQuote>;
  quoteByGeometry?(
    geometry: TollGeometry,
    vehicle: TollVehicle,
  ): Promise<TollQuote>;
}

export type {
  TollGeometry,
  TollQuote,
  TollStation,
  TollProvider,
  TollVehicle,
};
