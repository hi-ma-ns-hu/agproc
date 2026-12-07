"""
config.py — Application settings, loaded from environment variables.

Loading priority (highest first):
  1. Real environment variables  — injected by the platform (Render/HF/systemd)
  2. .env file                   — local dev only, never committed
  3. Default value below         — only for settings safe to assume

Fields with NO default are REQUIRED — the app crashes loudly at startup if missing.
A loud crash beats silently running misconfigured.
"""

from functools import lru_cache
from typing import Literal

from dotenv import load_dotenv
from pydantic import computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict

load_dotenv()


class Settings(BaseSettings):
  model_config = SettingsConfigDict(
    env_file='.env',
    env_file_encoding='utf-8',
    case_sensitive=True,
    extra='ignore',
  )

  # ── ENVIRONMENT ─────────────────────────────────────────────────────────────
  APP_ENV: Literal['DEVELOPMENT', 'STAGING', 'PRODUCTION'] = 'DEVELOPMENT'
  LOG_LEVEL: Literal['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'] = 'INFO'

  # ── STORAGE (Redis) ───────────────────────────────────────────────────────────
  REDIS_URL: str = ''
  DATABASE_URL: str

  # ── TRACING ──────────────────────────────────────────────
  TRACELOOP_API_ENDPOINT: str

  # ── MODEL ──────────────────────────────────────────────
  PROCUREMENT_MODEL: str = 'gpt-4o'
  OPENAI_API_KEY: str
  STT_MODEL: str = 'saaras:v3'
  TTS_MODEL: str = 'bulbul:v3'
  VOICE_LANGUAGE: str = 'hi-IN'
  SARVAM_API_KEY: str

  # ── COMMUNICATION ──────────────────────────────────────────────
  TWILIO_ACCOUNT_SID: str
  TWILIO_AUTH_TOKEN: str

  # ── DOMAIN CONFIG ────────────────────────────────────────────────────────────────
  CURRENCY: str = '₹'
  WEIGHT: str = 'quintal'

  # ── COMPUTED ────────────────────────────────────────────────────────────────
  @computed_field
  @property
  def IS_DEVELOPMENT(self) -> bool:
    return self.APP_ENV == 'DEVELOPMENT'


@lru_cache
def get_settings() -> Settings:
  return Settings()  # pyright: ignore[reportCallIssue]


settings = get_settings()
