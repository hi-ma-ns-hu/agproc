import pytest

from evals import SCENARIOS, PersonaCaller, run_call


@pytest.mark.parametrize('scenario', SCENARIOS, ids=lambda s: s.name)
async def test_scenario(scenario):
  caller = PersonaCaller(scenario.persona, scenario.goal)
  state, transcript = await run_call(caller, scenario.direction, f'sim-{scenario.name}', max_turns=scenario.max_turns)

  print('\n'.join(transcript))
  print(state.summary())

  scenario.check(state)
