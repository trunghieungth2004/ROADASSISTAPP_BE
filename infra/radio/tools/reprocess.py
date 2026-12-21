import argparse
import json
import os
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.asr import AsrEngine
from app.capture import segment_start, segment_timing
from app.config import load_settings
from app.gate import TrafficGate
from app.geocode import (
    HCMC_BOUNDS,
    load_gazetteer,
    resolve_gazetteer_path,
)
from app.remote_extract import build_extractor
from app.sources import load_sources


class NullStore:
    def write(self, source_id: str, payload: dict) -> None:
        return None

    def stats(self, source_id: str | None = None) -> dict[str, int]:
        return {"files": 0, "bytes": 0, "oldestAgeSeconds": 0}


def parse_bound(
    value: str | None,
    reference: datetime,
    tz: ZoneInfo,
) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if ":" in text and "T" not in text and " " not in text:
        parts = [int(part) for part in text.split(":")]
        while len(parts) < 3:
            parts.append(0)
        local = datetime.combine(
            reference.astimezone(tz).date(),
            time(parts[0], parts[1], parts[2]),
            tzinfo=tz,
        )
        return local.astimezone(timezone.utc)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise SystemExit(f"invalid time: {value}") from error
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=tz)
    return moment.astimezone(timezone.utc)


def main() -> None:
    parser = argparse.ArgumentParser(prog="reprocess")
    parser.add_argument("--source")
    parser.add_argument("--from", dest="start")
    parser.add_argument("--to", dest="end")
    parser.add_argument("--minutes", type=int, default=30)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--timezone", default=None)
    parser.add_argument("--output", default=None)
    parser.add_argument("--failed", action="store_true")
    args = parser.parse_args()

    settings = load_settings()
    tz = ZoneInfo(args.timezone or settings.timezone)
    sources = load_sources(settings)
    if args.source:
        sources = [source for source in sources if source.id == args.source]
    if not sources:
        raise SystemExit("no matching source")
    gazetteer = load_gazetteer(
        resolve_gazetteer_path(settings.gazetteer_path),
        HCMC_BOUNDS,
    )
    asr = AsrEngine(settings)
    directory = os.path.join(settings.data_dir, "audit")
    os.makedirs(directory, exist_ok=True)
    output = args.output or os.path.join(
        directory,
        f"reprocess-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.jsonl",
    )
    total = 0
    incidents = 0
    errors = 0
    for source in sources:
        audio_dir = source.failed_dir if args.failed else source.recent_dir
        try:
            names = sorted(os.listdir(audio_dir))
        except OSError:
            print("source", source.id, "no audio")
            continue
        starts = [
            (segment_start(name), name)
            for name in names
            if name.lower().endswith((".mp3", ".wav", ".m4a"))
        ]
        starts = [
            (moment, name)
            for moment, name in starts
            if moment is not None
        ]
        if not starts:
            print("source", source.id, "no audio")
            continue
        newest = max(moment for moment, _ in starts)
        start = parse_bound(args.start, newest, tz)
        end = parse_bound(args.end, newest, tz)
        if start is None:
            start = newest - timedelta(minutes=max(1, args.minutes))
        if end is None:
            end = newest + timedelta(seconds=settings.segment_seconds)
        selected = [
            (moment, name)
            for moment, name in starts
            if start <= moment <= end
        ]
        if args.limit > 0:
            selected = selected[-args.limit:]
        gate = TrafficGate(settings)
        extractor = build_extractor(
            settings,
            gazetteer,
            source.id,
            gate,
            NullStore(),
        )
        print(
            "source", source.id,
            "selected", len(selected),
            "from", start.isoformat(),
            "to", end.isoformat(),
        )
        for moment, name in sorted(selected):
            path = os.path.join(audio_dir, name)
            timing = segment_timing(path, settings.segment_seconds)
            record = {
                "reprocessedAt": datetime.now(timezone.utc).isoformat(),
                "source": source.id,
                "segment": name,
                "segmentStart": timing.get("segmentStart"),
                "segmentEnd": timing.get("segmentEnd"),
                "durationSeconds": timing.get("durationSeconds"),
            }
            try:
                asr_result = asr.transcribe(path)
                text = str(asr_result.get("text", ""))
                extraction = extractor.extract(
                    text,
                    source={
                        "station": source.name,
                        "frequency": source.frequency,
                        "heardAt": timing.get("segmentStart"),
                        "segment": name,
                    },
                    force=True,
                    timing=timing,
                )
                found = extraction.get("incidents") or []
                record.update({
                    "text": text,
                    "gate": extraction.get("gate"),
                    "engine": extraction.get("engine"),
                    "decision": extraction.get("decision"),
                    "incidents": found,
                })
                if found:
                    incidents += len(found)
                print(
                    "reprocessed", name,
                    "incidents", len(found),
                    "gate", extraction.get("gate"),
                )
            except Exception as error:
                errors += 1
                record["error"] = str(error)
                print("reprocess failed", name, error)
            with open(output, "a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(record, ensure_ascii=False) + "\n"
                )
            total += 1
    print(
        "reprocess_records", total,
        "incidents", incidents,
        "errors", errors,
        "file", output,
    )


if __name__ == "__main__":
    main()
