"""Verify an exported task receipt without opening a database or executing tools."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentic_core.companion.evidence import verify_receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('receipt', type=Path)
    args = parser.parse_args()
    try:
        if args.receipt.stat().st_size > 8_000_000:
            raise ValueError('Receipt exceeds 8 MB')
        print(json.dumps(verify_receipt(json.loads(args.receipt.read_text(encoding='utf-8'))), indent=2))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({'status': 'FAIL', 'reason': str(exc)}))
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
