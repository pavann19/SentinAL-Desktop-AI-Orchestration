"""Explicit backup or restore to a NEW folder; never overwrite an existing installation."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentic_core.companion.backup import backup, restore


def main():
    parser = argparse.ArgumentParser()
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument('--backup-data')
    choice.add_argument('--restore-from')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    result = backup(args.backup_data, args.output) if args.backup_data else restore(args.restore_from, args.output)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
