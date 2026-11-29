import asyncio
import uuid

from utils import configure_logging, init_tracing

from .driver import HumanCaller, run_call  # noqa: E402

configure_logging()
init_tracing()


async def run():
  print('=' * 60)
  print('Procurement agent - keyboard harness (drives the real ConversationBridge, same as a live call)')
  direction = input('Who starts the call? [i]nbound (farmer speaks first) / [o]utbound (agent speaks first): ').strip().lower()
  direction = 'outbound' if direction.startswith('o') else 'inbound'
  print(f'Simulating a{"n" if direction == "outbound" else ""} {direction} call.')
  print('Type as the farmer. /quit to exit. /state to dump state anytime.')
  print('=' * 60)

  state, _ = await run_call(HumanCaller(), direction, f'harness-{uuid.uuid4().hex[:8]}', interactive=True)

  print('\n' + '=' * 60)
  print('CALL DONE')
  print(f'Verdict: {state.qualification.verdict.value}')
  print(f'Reason: {state.qualification.reason}')

  if state.qualification.price:
    print(f'Target Price: {state.qualification.price.value} {state.qualification.price.unit}')

  print('=' * 60)


if __name__ == '__main__':
  asyncio.run(run())
