#!/usr/bin/env python3
import argparse
from pathlib import Path


def export(bpe_model: str, output: str = "") -> str:
    import sentencepiece as spm

    model_path = Path(bpe_model)
    target = Path(output) if output else model_path.with_suffix(".vocab")
    processor = spm.SentencePieceProcessor()
    processor.Load(str(model_path))
    with open(target, "w", encoding="utf-8") as handle:
        for piece_id in range(processor.get_piece_size()):
            piece = processor.id_to_piece(piece_id)
            handle.write(f"{piece}\t{processor.get_score(piece_id)}\n")
    return str(target)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bpe-model", required=True)
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    print(export(args.bpe_model, args.output))


if __name__ == "__main__":
    main()
