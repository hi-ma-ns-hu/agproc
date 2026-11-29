from typing import Any, Protocol

from pipecat.frames.frames import EndFrame, TextFrame, TranscriptionFrame
from pipecat.processors.frame_processor import FrameDirection
from pydantic import BaseModel

from services import ConversationBridge, ConversationState, build_conversation_state, conversation
from utils import LLMCallFailed, get_llm_response

_PERSONA_MODEL = 'gpt-4o-mini'  # cheap - this plays the test double, not the system under test


class CallerTurn(BaseModel):
  """One line from a real person, and whether they're done talking."""
  message: str = ''
  hang_up: bool = False


class Caller(Protocol):
  async def next_line(self, transcript: list[str]) -> CallerTurn: ...


class HumanCaller:
  """A real person types the farmer's lines. /quit hangs up; /state is intercepted by run_call() itself, before it ever reaches here."""
  async def next_line(self, transcript: list[str]) -> CallerTurn:
    while True:
      text = input('\n[farmer] ').strip()
      if text in {'/quit', '/exit'}:
        return CallerTurn(hang_up=True)
      if text:
        return CallerTurn(message=text)


class PersonaCaller:
  """An LLM plays the farmer: given a persona and a goal, decides the next line - and when the call feels done - based on the transcript so far."""

  def __init__(self, persona: str, goal: str):
    self.persona = persona
    self.goal = goal

  async def next_line(self, transcript: list[str]) -> CallerTurn:
    system_prompt = (
      f'{self.persona}\n\n'
      f'Your situation: {self.goal}\n\n'
      'You are playing the FARMER side of a phone call with a produce-buying agent. Below is the call '
      "transcript so far. Respond with only your next spoken line as the farmer - natural, conversational, "
      "reacting to what the agent just said, not reciting your whole situation at once or repeating its exact "
      "phrasing. Set hang_up=true once the call has run its natural course (you got a clear answer, you were "
      'declined, or there is nothing left to usefully say) instead of writing a closing line as the message.'
    )
    transcript_text = '\n'.join(transcript) if transcript else '(the call has just connected - nothing said yet)'
    messages = [
      {'role': 'system', 'content': system_prompt},
      {'role': 'user', 'content': transcript_text},
    ]

    try:
      return await get_llm_response(messages, CallerTurn, model=_PERSONA_MODEL)
    except LLMCallFailed:
      return CallerTurn(hang_up=True)


async def run_call(caller: Caller, direction: str, conversation_id: str, interactive: bool = False, max_turns: int = 12) -> tuple[ConversationState, list[str]]:
  """
  Drives one real ConversationBridge (the same one services/voice/orchestrator.py uses in
  production) with text turns from `caller`, instead of real audio through a pipecat pipeline.
  Returns the final state and the full transcript, text-only and channel-agnostic by construction.
  """
  bridge = ConversationBridge(conversation, build_conversation_state, conversation_id, direction)
  captured: list[Any] = []

  async def _capture(frame: Any, frame_direction: FrameDirection | None = None) -> None:
    captured.append(frame)

  bridge.push_frame = _capture

  def _drain_bot_reply() -> tuple[str, bool]:
    text = ''.join(f.text for f in captured if isinstance(f, TextFrame))
    ended = any(isinstance(f, EndFrame) for f in captured)
    captured.clear()
    return text, ended

  transcript: list[str] = []

  if direction == 'outbound':
    await bridge.speak_outbound_opening()
    bot_text, _ = _drain_bot_reply()
    transcript.append(f'[bot] {bot_text}')
    if interactive:
      print(f'\n[bot] {bot_text}')

  turns_taken = 0
  while turns_taken < max_turns:
    caller_turn = await caller.next_line(transcript)

    if interactive and caller_turn.message == '/state':
      print('\n--- state ---')
      print(bridge.state.summary())
      continue

    if caller_turn.hang_up:
      break

    turns_taken += 1
    transcript.append(f'[farmer] {caller_turn.message}')

    frame = TranscriptionFrame(text=caller_turn.message, user_id='sim', timestamp='')
    await bridge.process_frame(frame, FrameDirection.DOWNSTREAM)

    bot_text, ended = _drain_bot_reply()
    transcript.append(f'[bot] {bot_text}')
    if interactive:
      print(f'\n[bot] {bot_text}')
      print('\n--- state ---')
      print(bridge.state.summary())

    if ended:
      break

  return bridge.state, transcript
