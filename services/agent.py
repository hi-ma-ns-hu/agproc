import json
import re
from dataclasses import asdict
from enum import Enum

from pydantic import BaseModel

from config import settings
from utils import LLMCallFailed, get_llm_response, get_logger, get_tracer

from .contract import ConversationOutput, ExtractionOutput, ReplyOutput
from .extraction import apply_updates
from .prompt import CLOSING_INSTRUCTION, build_crop_confirmation_prompt, build_crop_decline_offer_instruction, build_extraction_prompt, build_grade_confirmation_prompt, build_grade_nearest_offer_instruction, build_system_prompt
from .qualification import nearest_grade_by_price, qualify
from .refdata import crop_config as config
from .refdata import load_refdata
from .schema import ConversationHistory, ConversationInitiator, ConversationState, Qualification, Role, Verdict
from .tools import TOOLS
from .validation import is_completed, is_done, unconfirmed

logger = get_logger(__name__)
tracer = get_tracer(__name__)

_TRAILING_JSON_SYNTAX = re.compile(r'["\}\],]+\s*$')


_STRAY_BRACKETS = re.compile(r'[\{\}\[\]]')


def _clean_reply(text: str) -> str:
  cleaned = _TRAILING_JSON_SYNTAX.sub('', text).rstrip()
  if _STRAY_BRACKETS.search(cleaned):
    logger.warning('reply.suspicious_syntax', reply=cleaned)
  return cleaned


def build_conversation_state(conversation_id: str, direction: str = 'inbound') -> ConversationState:
  """Build the initial state for one call, given who initiated it ('inbound' or 'outbound')."""
  state = ConversationState()
  state.meta.initiated_by = ConversationInitiator.US if direction == 'outbound' else ConversationInitiator.THEM
  state.meta.conversation_id = conversation_id
  return state


def _execute_tool(name: str, args: dict, refdata: dict) -> str:
  return f'Unknown tool: {name}'


async def _resolve_tool_calls[T: BaseModel](message, messages: list[dict], refdata: dict, state: ConversationState, turn_num: int, output_cls: type[T] = ReplyOutput) -> T:
  """
  Execute the tool(s) the model requested. Only the tool's result gets persisted to state.history, as plain content.
  """
  for tool_call in message.tool_calls:
    args = json.loads(tool_call.function.arguments)
    result_txt = _execute_tool(tool_call.function.name, args, refdata)

    logger.info('tool.call', turn=turn_num, tool=tool_call.function.name, args=tool_call.function.arguments, result=result_txt)

    messages.append({'role': 'assistant', 'tool_calls': [{'id': tool_call.id, 'type': 'function', 'function': {'name': tool_call.function.name, 'arguments': tool_call.function.arguments}}]})
    messages.append({'role': 'tool', 'tool_call_id': tool_call.id, 'content': result_txt})
    state.history.append(ConversationHistory(role=Role.TOOL, content=result_txt))

  result = await get_llm_response(messages, output_cls, tools=TOOLS or None, model=settings.PROCUREMENT_MODEL)
  if not isinstance(result, output_cls):
    raise LLMCallFailed('Model requested a second tool call in one conversation turn - not supported yet.')
  return result


async def conversation(input: str, state: ConversationState, channel: str = 'voice', is_opening_turn: bool = False) -> dict:
  result = await _conversation(input, state, channel, is_opening_turn)
  logger.info('turn.state', turn=state.meta.turn_count, state=_state_snapshot(result['state']))
  return result


def _state_snapshot(state: ConversationState) -> dict:
  """Full post-turn state for the turn.state log event. History is dropped - the transcript is already in turn.input/turn.reply, and repeating it every turn grows the log quadratically."""

  def enum_values(items: list[tuple[str, object]]) -> dict:
    return {k: (v.value if isinstance(v, Enum) else v) for k, v in items}

  snapshot = asdict(state, dict_factory=enum_values)
  snapshot.pop('history')
  return snapshot


async def _conversation(input: str, state: ConversationState, channel: str, is_opening_turn: bool) -> dict:
  """
  One turn of the conversation, split into two calls with different inputs:
    - NLU (extraction): sees only the current record snapshot + the last thing we said + this one message. It decides `updates`. Deliberately NOT given the full transcript, so it can't silently re-derive/re-judge a field's confidence by re-reading old turns it wasn't asked about this turn - it only has this turn's message to go on.
    - NLG (reply): sees the full transcript (as before) + the record already updated by NLU, and
      decides only what to say next.
  """
  refdata = load_refdata()
  turn_num = state.meta.turn_count + 1
  logger.info('turn.input', turn=turn_num, input=input)

  with tracer.start_as_current_span('agent.turn', attributes={'turn': turn_num, 'channel': channel}):
    old_crop_value = state.claimed.crop.value
    crop_config = config(old_crop_value, refdata) if old_crop_value else None

    # --- NLU: narrow extraction call, scoped to this one message ---
    if is_opening_turn:
      extracted_updates = list()
    else:
      last_question = state.history[-1].content if state.history else None
      extraction_prompt = build_extraction_prompt(channel=channel, refdata=refdata, record=state.claimed, last_question=last_question, farmer_input=input)
      extraction_messages = [{'role': 'system', 'content': extraction_prompt}, {'role': 'user', 'content': input}]

      try:
        with tracer.start_as_current_span('agent.extraction'):
          extraction_result = await get_llm_response(extraction_messages, ExtractionOutput, model=settings.PROCUREMENT_MODEL)
      except LLMCallFailed:
        logger.error('turn.extraction_failed', turn=turn_num, exc_info=True)
        return {'reply': "Sorry, I'm having trouble right now - could you say that again?", 'state': state, 'done': False}

      extracted_updates = extraction_result.updates

    logger.info('turn.extracted', turn=turn_num, updates=[u.model_dump() for u in extracted_updates])

    # apply extracted updates
    updates, rejected_fields = apply_updates(state.claimed, extracted_updates, turn_num, crop_config=crop_config)
    logger.info('turn.updates_applied', turn=turn_num, applied=updates, total=len(extracted_updates), rejected=rejected_fields)
    state.extras.rejected_fields = rejected_fields

    # qualify (re-resolve crop config: this turn's updates may have just supplied the crop)
    crop_value = state.claimed.crop.value
    if old_crop_value is not None and crop_value is not None and crop_value != old_crop_value:
      state.claimed.reset_crop_dependent_fields(keep_turn=turn_num)
      state.qualification = Qualification()
      state.extras.crop_decline_offer_made = False
      logger.info('turn.crop_changed', turn=turn_num, from_crop=old_crop_value, to_crop=crop_value)
    crop_config = config(crop_value, refdata) if crop_value else None

    if crop_value and crop_config is None and not state.qualification.is_decided() and state.claimed.crop.confirmation_asked != crop_value:
      state.claimed.crop.confirmation_asked = crop_value
      confirm_prompt = build_crop_confirmation_prompt(channel=channel, crop=crop_value, farmer_input=input)
      confirm_messages = [{'role': 'system', 'content': confirm_prompt}]
      with tracer.start_as_current_span('agent.crop_confirmation'):
        confirm_output = await get_llm_response(confirm_messages, ConversationOutput, model=settings.PROCUREMENT_MODEL)
      confirm_output.reply = _clean_reply(confirm_output.reply)

      logger.info('turn.crop_confirmation_asked', turn=turn_num, crop=crop_value)
      state.history.append(ConversationHistory(role=Role.USER, content=input))
      state.history.append(ConversationHistory(role=Role.ASSISTANT, content=confirm_output.reply))
      state.meta.turn_count = turn_num
      return {'reply': confirm_output.reply, 'state': state, 'done': False}

    grade_value = state.claimed.grade.value
    if crop_value is not None and grade_value and crop_config is not None and 'grades' in crop_config and grade_value not in crop_config['grades'] and not state.qualification.is_decided() and state.claimed.grade.confirmation_asked != grade_value:
      state.claimed.grade.confirmation_asked = grade_value
      state.extras.grade_nearest_offer_made = False
      confirm_prompt = build_grade_confirmation_prompt(channel=channel, crop=crop_value, grade=grade_value, valid_grades=list(crop_config['grades']), farmer_input=input)
      confirm_messages = [{'role': 'system', 'content': confirm_prompt}]
      with tracer.start_as_current_span('agent.grade_confirmation'):
        confirm_output = await get_llm_response(confirm_messages, ConversationOutput, model=settings.PROCUREMENT_MODEL)
      confirm_output.reply = _clean_reply(confirm_output.reply)

      logger.info('turn.grade_confirmation_asked', turn=turn_num, crop=crop_value, grade=grade_value)
      state.history.append(ConversationHistory(role=Role.USER, content=input))
      state.history.append(ConversationHistory(role=Role.ASSISTANT, content=confirm_output.reply))
      state.meta.turn_count = turn_num
      return {'reply': confirm_output.reply, 'state': state, 'done': False}

    qualified = False
    if crop_value and (crop_config is None or is_completed(state.claimed, crop_config)):
      state.qualification = qualify(state.claimed, refdata)
      qualified = True
      logger.info('turn.qualified', turn=turn_num, verdict=state.qualification.verdict.value, reason=state.qualification.reason)

    unprocurable_decline = qualified and crop_config is None and state.qualification.verdict == Verdict.DECLINE
    offer_alternative = unprocurable_decline and not state.extras.crop_decline_offer_made

    unmatched_grade_decline = qualified and crop_config is not None and 'grades' in crop_config and grade_value is not None and grade_value not in crop_config['grades'] and state.qualification.verdict == Verdict.DECLINE
    nearest_grade = None
    if unmatched_grade_decline and crop_config is not None and not state.extras.grade_nearest_offer_made and not state.claimed.price.needs_confirmation():
      price_measure = state.claimed.price.value
      if price_measure is not None and price_measure.value is not None:
        nearest_grade = nearest_grade_by_price(crop_config['grades'], price_measure.value)
    offer_nearest_grade = nearest_grade is not None

    if offer_alternative:
      state.extras.crop_decline_offer_made = True
      done = False
      logger.info('turn.crop_decline_offer', turn=turn_num, crop=crop_value)
    elif offer_nearest_grade:
      state.extras.grade_nearest_offer_made = True
      done = False
      logger.info('turn.grade_nearest_offer', turn=turn_num, crop=crop_value, asked_grade=grade_value, offered_grade=nearest_grade)
    else:
      done = state.qualification.is_decided() and (crop_config is None or is_done(state, crop_config))

    # --- NLG: reply generation, full transcript, record already updated above ---
    unconfirmed_fields = unconfirmed(state.claimed, crop_config) if crop_config else list()
    reply_prompt = build_system_prompt(channel=channel, refdata=refdata, state=state, unconfirmed_fields=unconfirmed_fields, is_opening_turn=is_opening_turn)
    if offer_alternative and crop_value is not None:
      reply_prompt += build_crop_decline_offer_instruction(crop_value, refdata)
    elif offer_nearest_grade and crop_value is not None and grade_value is not None and nearest_grade is not None and crop_config is not None:
      reply_prompt += build_grade_nearest_offer_instruction(crop_value, grade_value, nearest_grade, crop_config)
    elif offer_nearest_grade:
      logger.error('turn.nearest_grade_offer_invariant_broken', turn=turn_num, crop=crop_value, grade=grade_value)
    elif qualified and done:
      reply_prompt += CLOSING_INSTRUCTION

    reply_messages = [{'role': 'system', 'content': reply_prompt}]
    reply_messages += [{'role': history.role.value, 'content': history.content} for history in state.history]
    reply_messages.append({'role': 'user', 'content': input})

    try:
      with tracer.start_as_current_span('agent.reply'):
        reply_result = await get_llm_response(reply_messages, ReplyOutput, tools=TOOLS or None, model=settings.PROCUREMENT_MODEL)

        if not isinstance(reply_result, ReplyOutput):
          reply_output = await _resolve_tool_calls(reply_result, reply_messages, refdata, state, turn_num, ReplyOutput)
        else:
          reply_output = reply_result

    except LLMCallFailed:
      logger.error('turn.reply_failed', turn=turn_num, exc_info=True)
      return {'reply': "Sorry, I'm having trouble right now - could you say that again?", 'state': state, 'done': False}

    reply_output.reply = _clean_reply(reply_output.reply)
    logger.info('turn.reply', turn=turn_num, reply=reply_output.reply, done=done)

    # update state history - append-only, never rewritten
    state.history.append(ConversationHistory(role=Role.USER, content=input))
    state.history.append(ConversationHistory(role=Role.ASSISTANT, content=reply_output.reply))
    state.meta.turn_count = turn_num

    return {'reply': reply_output.reply, 'state': state, 'done': done}
