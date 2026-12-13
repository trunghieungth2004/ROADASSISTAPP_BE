import argparse
import json
import logging
import os
from dataclasses import replace
from datetime import datetime, timezone

from .asr import AsrEngine
from .config import load_settings
from .events import EventBus
from .gate import TrafficGate
from .incidents import IncidentStore
from .geocode import HCMC_BOUNDS, Gazetteer
from .publish import Publisher
from .remote_extract import build_extractor
from .sources import load_sources
from .transcripts import TranscriptStore
from .worker import RadioWorker


def main() -> None:
    parser = argparse.ArgumentParser(prog="radio")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("transcribe", "process", "extract"):
        command = subparsers.add_parser(name)
        command.add_argument("file")
    args = parser.parse_args()
    logging.basicConfig(level="INFO")
    settings = load_settings()
    gazetteer_path = settings.gazetteer_path
    if not os.path.exists(gazetteer_path):
        gazetteer_path = "/app/data/hcmc_gazetteer.json"
    if not os.path.exists(gazetteer_path):
        gazetteer_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "data",
            "hcmc_gazetteer.json",
        )
    gazetteer = Gazetteer(gazetteer_path, HCMC_BOUNDS)
    asr = AsrEngine(settings)
    if args.command == "transcribe":
        print(json.dumps(asr.transcribe(args.file), ensure_ascii=False, indent=2))
        return
    sources = load_sources(settings)
    store = TranscriptStore(settings)
    extractors = {}
    for source in sources:
        gate = TrafficGate(replace(
            settings,
            gate_config_path=source.gate_config_path,
        ))
        extractors[source.id] = build_extractor(
            settings,
            gazetteer,
            source.id,
            gate,
            store,
        )
    publisher = Publisher(settings)
    events = EventBus(settings)
    incidents = IncidentStore(settings)
    worker = RadioWorker(
        settings,
        asr,
        extractors,
        publisher,
        sources,
        events,
        incidents,
    )
    extractor = extractors.get("voh3")
    if extractor is None and extractors:
        extractor = next(iter(extractors.values()))
    if args.command == "extract":
        asr_result = asr.transcribe(args.file)
        source = {
            "station": settings.station_name,
            "frequency": settings.station_frequency,
            "heardAt": datetime.now(timezone.utc).isoformat(),
            "segment": os.path.basename(args.file),
        }
        extraction = extractor.extract(
            str(asr_result.get("text", "")),
            source=source,
        )
        request = extraction.get("request") or {
            "source": source,
            "transcript": extraction.get("text", ""),
            "incidents": extraction.get("incidents", []),
        }
        print(json.dumps(request, ensure_ascii=False, indent=2))
        return
    print(
        json.dumps(
            worker.process_upload(args.file),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
