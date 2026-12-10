import {containsTerm, normalise} from "./radioText";
import {intersectionBetween, roadIndexFor} from "./segmentIndex";

type AnchorCandidate = {
  name: string;
  aliases?: string[];
  lat: number;
  lng: number;
  kind?: string;
};

const ROAD_LIKE_KINDS = new Set(["road", "bridge", "tunnel", "junction"]);

const sentenceWindow = (transcript: string, quote: string): string => {
  const target = normalise(quote);
  if (!target) return normalise(transcript);
  const sentences = transcript.split(/(?<=[.!?])\s+/);
  const normalised = sentences.map((sentence) => normalise(sentence));
  const index = normalised.findIndex((sentence) =>
    sentence.includes(target)
  );
  if (index === -1) return normalise(transcript);
  const start = Math.max(0, index - 1);
  const end = Math.min(sentences.length, index + 2);
  return normalise(sentences.slice(start, end).join(" "));
};

const derivedAnchors = (
  road: AnchorCandidate | undefined,
  transcript: string,
  quote: string,
  candidates: AnchorCandidate[],
  exclude: Set<string> = new Set(),
): AnchorCandidate[] => {
  if (!road) return [];
  const roadIndex = roadIndexFor(road.name);
  if (roadIndex === undefined) return [];
  const window = sentenceWindow(transcript, quote);
  if (!window) return [];
  const found: AnchorCandidate[] = [];
  const seen = new Set<string>();
  for (const candidate of candidates) {
    if (candidate.name === road.name) continue;
    if (!ROAD_LIKE_KINDS.has(candidate.kind ?? "")) continue;
    const anchorIndex = roadIndexFor(candidate.name);
    if (anchorIndex === undefined) continue;
    const mentioned = [candidate.name, ...(candidate.aliases ?? [])]
      .some((value) => {
        const key = normalise(value);
        return key.length >= 4 && containsTerm(window, key);
      });
    if (!mentioned) continue;
    const key = normalise(candidate.name);
    if (exclude.has(key)) continue;
    if (seen.has(key)) continue;
    const shared = intersectionBetween(
      [roadIndex, anchorIndex],
      {lat: road.lat, lng: road.lng},
    );
    if (!shared) continue;
    seen.add(key);
    found.push(candidate);
    if (found.length > 2) break;
  }
  return found.length <= 2 ? found : [];
};

export {derivedAnchors};
export type {AnchorCandidate};
