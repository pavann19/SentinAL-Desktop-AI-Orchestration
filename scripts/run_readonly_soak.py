"""Seven-day isolated S6 goal soak. Only the fixed read-only 'hello' goal runs.

Never enables autonomous goals in the live backend. Gaps/sleep/restarts are
reported; elapsed calendar time alone cannot satisfy the coverage gate.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def run_cycle(memory) -> dict:
    from agentic_core.event_bus import _poll_once, make_event_handler
    from capabilities.system.api_wrapper import process_command
    events = []

    async def broadcast(event):
        events.append(event)

    async def run_goal(description):
        if description != 'hello':
            raise ValueError('Soak runner accepts only the fixed read-only fixture')
        return await process_command(description, autonomous=True)

    handler = make_event_handler(broadcast=broadcast, run_goal=run_goal, autonomous_goals_on=True)
    task_id = uuid.uuid4().hex
    memory.register_scheduled_task(task_id, 'hello', time.time() - 1, time.time(), kind='goal')
    for task in _poll_once(memory):
        await handler(task)
    memory.complete_scheduled_task(task_id, time.time())
    return {'time': time.time(), 'events': events,
            'passed': len(events) == 1 and events[0].get('execution') == 'Success'}


async def main_async(args):
    from agentic_core.memory_hook import MemoryManager
    args.output.mkdir(parents=True, exist_ok=True)
    state_path = args.output / 'status.json'
    if state_path.exists():
        raise RuntimeError('Output already has a run; use a new directory to avoid overwriting evidence.')
    memory = MemoryManager(db_path=str(args.output / 'soak.sqlite'))
    state = {'status': 'running', 'scope': 'isolated real due-row/event-handler/autonomous read-only hello; not broad desktop autonomy',
             'started_at': time.time(), 'required_seconds': args.seconds, 'interval_seconds': args.interval,
             'checks': 0, 'failures': 0, 'gaps': 0, 'covered_seconds': 0.0}
    previous = time.monotonic()
    try:
        while time.time() - state['started_at'] < args.seconds:
            if (args.output / 'STOP').exists():
                state['status'] = 'stopped'
                break
            now = time.monotonic()
            gap = now - previous
            if state['checks']:
                if gap > args.interval * 1.5:
                    state['gaps'] += 1
                else:
                    state['covered_seconds'] += gap
            previous = now
            try:
                result = await asyncio.wait_for(run_cycle(memory), timeout=90)
            except Exception as error:  # noqa: BLE001 -- Persist any failed cycle, then keep observing.
                result = {'time': time.time(), 'passed': False, 'error': f'{type(error).__name__}: {error}'}
            state['checks'] += 1
            state['failures'] += not result['passed']
            state['last_check_at'] = time.time()
            with (args.output / 'cycles.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(result) + '\n')
            state_path.write_text(json.dumps(state, indent=2), encoding='utf-8')
            if args.once:
                state['status'] = 'single_cycle_complete'
                break
            await asyncio.sleep(args.interval)
        else:
            state['status'] = 'complete'
    finally:
        state['gate_passed'] = (state['status'] == 'complete' and state['failures'] == 0 and state['gaps'] == 0
                                and state['covered_seconds'] >= args.seconds - args.interval * 1.5)
        state_path.write_text(json.dumps(state, indent=2), encoding='utf-8')
        memory.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--seconds', type=float, default=7 * 86400)
    parser.add_argument('--interval', type=float, default=300)
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    if args.seconds <= 0 or args.interval <= 0:
        parser.error('seconds and interval must be positive')
    asyncio.run(main_async(args))


if __name__ == '__main__':
    main()
