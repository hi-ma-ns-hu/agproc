from collections.abc import Callable
from dataclasses import dataclass

from services import Confidence, ConversationState, Verdict

IMPATIENT = "You're a busy farmer in a hurry. Keep answers short, don't repeat yourself, and get a little terse if the agent asks something you feel you already answered."

STRAIGHTFORWARD = "You're a plain-spoken farmer. Answer directly and clearly, one or two things per turn, in a natural conversational way - not reciting your entire situation in one breath unless asked to summarize."

CONFUSED_FIRST_TIMER = "You've never dealt with a produce-buying agent before and aren't totally sure what they're asking for. Answer a bit hesitantly, and occasionally ask what something means before answering."

SKEPTICAL = "You're a skeptical farmer who doesn't trust random callers easily. Ask at most one guarded question about who they are or why they're calling. Whatever they answer, accept it and from then on answer their questions plainly - don't keep pressing about the company, and don't be rude."


@dataclass
class Scenario:
  name: str
  direction: str  # 'inbound' | 'outbound'
  persona: str
  goal: str  # the ground-truth facts this caller has, in the LLM's own words
  check: Callable[[ConversationState], None]  # plain asserts against the final state
  max_turns: int = 12


def _check_happy_path_wheat(state: ConversationState) -> None:
  assert state.qualification.verdict == Verdict.NEGOTIATE, f'expected NEGOTIATE, got {state.qualification.verdict}'
  assert state.claimed.crop.value == 'wheat', f'expected crop wheat, got {state.claimed.crop.value!r}'
  assert state.claimed.price.confidence == Confidence.HIGH, 'expected price confirmed at HIGH confidence'


def _check_happy_path_onion_graded(state: ConversationState) -> None:
  assert state.qualification.verdict == Verdict.NEGOTIATE, f'expected NEGOTIATE, got {state.qualification.verdict}'
  assert state.claimed.crop.value == 'onion', f'expected crop onion, got {state.claimed.crop.value!r}'
  assert state.claimed.grade.value == 'super', f'expected grade super, got {state.claimed.grade.value!r}'


def _check_crop_confirmation_then_decline_offer(state: ConversationState) -> None:
  assert state.qualification.verdict == Verdict.DECLINE, f'expected DECLINE, got {state.qualification.verdict}'
  assert state.extras.crop_decline_offer_made, 'expected the bot to offer an alternative crop (wheat/onion) after declining mango'


def _check_grade_confirmation_then_nearest_offer(state: ConversationState) -> None:
  assert state.qualification.verdict == Verdict.DECLINE, f'expected DECLINE, got {state.qualification.verdict}'
  assert state.extras.grade_nearest_offer_made, 'expected the bot to offer a nearest known grade after the invalid grade was reaffirmed'


def _check_decline_price_above_ceiling(state: ConversationState) -> None:
  assert state.qualification.verdict == Verdict.DECLINE, f'expected DECLINE, got {state.qualification.verdict}'


def _check_forward_standing_crop(state: ConversationState) -> None:
  assert state.qualification.verdict == Verdict.FORWARD, f'expected FORWARD, got {state.qualification.verdict}'


SCENARIOS = [
  Scenario(
    name='happy_path_negotiate_wheat',
    direction='inbound',
    persona=IMPATIENT,
    goal='You have wheat to sell: about 25 quintal, already harvested, sitting at your farm gate near Nashik. You are asking ₹2400 per quintal. Give these facts plainly as they are asked, not all in one breath.',
    check=_check_happy_path_wheat,
  ),
  Scenario(
    name='happy_path_negotiate_onion_graded',
    direction='inbound',
    persona=STRAIGHTFORWARD,
    goal='You have onion to sell: "super" grade, 15 quintal, already harvested, at your farm near Nashik. You are asking ₹2250 per quintal.',
    check=_check_happy_path_onion_graded,
  ),
  Scenario(
    name='crop_confirmation_then_decline_offer',
    direction='inbound',
    persona=CONFUSED_FIRST_TIMER,
    goal=('You have mango to sell, about 30 quintal. If the agent asks you to confirm that you said "mango", say yes, that is right. If the agent then tells you they do not buy mango and offers something else instead (like wheat or onion), politely say you do not have those, and that you are done for now.'),
    check=_check_crop_confirmation_then_decline_offer,
  ),
  Scenario(
    name='grade_confirmation_then_nearest_offer',
    direction='inbound',
    persona=STRAIGHTFORWARD,
    goal=('You have onion to sell: about 15 quintal, already harvested, at your farm near Nashik. You call the grade "A grade" (that is just what you call it) and you are asking exactly ₹2150 per quintal. If the agent asks you to confirm the grade, reaffirm "A grade" exactly - do not switch to one of the grade names the agent lists. State the price plainly and exactly once, with the unit, when asked.'),
    check=_check_grade_confirmation_then_nearest_offer,
  ),
  Scenario(
    name='decline_price_above_ceiling',
    direction='outbound',
    persona=SKEPTICAL,
    goal='You have wheat: 25 quintal, already harvested, at your farm near Nashik. You are asking ₹2800 per quintal and are not willing to go lower than that.',
    check=_check_decline_price_above_ceiling,
  ),
  Scenario(
    name='forward_standing_crop',
    direction='inbound',
    persona=STRAIGHTFORWARD,
    goal='You have wheat: about 25 quintal, still standing in the field (not harvested yet), at your farm near Nashik. You expect to ask around ₹2400 per quintal once it is ready.',
    check=_check_forward_standing_crop,
  ),
]
