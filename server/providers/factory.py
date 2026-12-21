"""Сборка провайдеров по проверенным настройкам приложения."""
from typing import Any

from ..services.providers import Providers
from .mock import MockAsr, MockLlm, MockTts


def build(asr: str, llm: str, tts: str, mock_asr_texts: list[str] | None = None, *,
          tts_url: str = "", asr_url: str = "", timeout_s: float = 30.0, settings: Any = None) -> Providers:
    """Провайдеры по именам из настроек: ASR - mock, tinyasr, gigaam4, openramble или sherpa; LLM — mock или deepseek; TTS — mock или silero."""
    if asr == "mock":
        asr_provider: Any = MockAsr(mock_asr_texts) if mock_asr_texts else MockAsr()
    elif asr == "tinyasr":
        if not asr_url.startswith(("ws://", "wss://")):
            raise SystemExit("VASYA_ASR_PROVIDER=tinyasr требует WebSocket VASYA_ASR_URL")
        from .tinyasr import TinyAsr
        asr_provider = TinyAsr(asr_url, timeout_s=timeout_s, mode=getattr(settings, "asr_mode", "recording"))
    elif asr in ("sherpa", "gigaam4", "openramble"):
        if not asr_url:
            raise SystemExit(f"VASYA_ASR_PROVIDER={asr} требует VASYA_ASR_URL")
        if asr != "sherpa":
            if not asr_url.startswith(("http://", "https://")):
                raise SystemExit(f"{asr} требует HTTP VASYA_ASR_URL")
            if getattr(settings, "asr_mode", "recording") != "recording":
                raise SystemExit(f"{asr} поддерживает только VASYA_ASR_MODE=recording")
        from .sherpa_http import SherpaHttpAsr
        asr_provider = SherpaHttpAsr(asr_url, timeout_s=timeout_s, provider=asr)
    else:
        raise SystemExit(f"ASR-провайдер {asr!r} неизвестен (mock, tinyasr, gigaam4, openramble, sherpa)")
    if llm == "mock":
        llm_provider: Any = MockLlm()
    elif llm == "deepseek":
        from .deepseek import DeepSeekLlm
        s = settings
        llm_provider = DeepSeekLlm(s.deepseek_api_key.get_secret_value(), s.deepseek_model,
                                   base_url=s.deepseek_base_url, effort=s.llm_effort,
                                   max_tokens=s.llm_max_tokens, temperature=s.llm_temperature,
                                   timeout_s=timeout_s)
    else:
        raise SystemExit(f"LLM-провайдер {llm!r} неизвестен (mock, deepseek)")
    if tts == "mock":
        tts_provider = MockTts()
    elif tts in ("silero", "gigaedge"):
        if not tts_url:
            raise SystemExit(f"VASYA_TTS_PROVIDER={tts} требует VASYA_TTS_URL")
        from .silero_http import SileroHttpTts
        tts_provider = SileroHttpTts(tts_url, timeout_s=timeout_s)
        tts_provider.name = tts
    else:
        raise SystemExit(f"TTS-провайдер {tts!r} неизвестен (mock, silero, gigaedge)")
    return Providers(asr_provider, llm_provider, tts_provider)
