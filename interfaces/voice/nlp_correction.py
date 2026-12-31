import concurrent.futures
import os
import re
import threading

# Known LLM refusal/hallucination patterns to detect and discard
_REFUSAL_PATTERNS = [
    r"^i can'?t",
    r"^i (don't|cannot|won't|will not|am unable)",
    r"^(i'm )?sorry",
    r"^as an ai",
    r"^i (don't|do not) have (the ability|access)",
    r"^i (don't|do not) know",
    r"^i am not able",
    r"^please (note|be aware)",
    r"^i (am|'m) a (language model|ai|assistant)",
]
_REFUSAL_RE = re.compile("|".join(_REFUSAL_PATTERNS), re.IGNORECASE)

# Fix 2.6: Timeout for LLM call — falls back to original transcript if Ollama is slow
_CORRECTION_TIMEOUT = float(os.getenv("NLP_CORRECTION_TIMEOUT", "3.0"))


class TranscriptionCorrector:
    """
    Preserve recognized command text by default, without loading a model.
    Optional case polishing has a bounded wait and one in-flight request.
    Model output cannot change command words, punctuation, paths or URLs.
    """
    def __init__(self):
        from config.settings import BrainConfig
        self._lock = threading.Lock()
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="STT-polish")
        self._pending = None
        self.llm = None
        enabled = os.getenv("SENTINAL_NEURAL_CORRECTION", "0").lower() in ("1", "true", "yes")
        print(f"[STT Corrector] Neural polishing {'enabled' if enabled else 'disabled; preserving transcript'}.")
        try:
            if enabled:
                self.llm = BrainConfig.get_correction_llm()
        except Exception as e:
            print(f"[STT Corrector] Failed to initialize LLM: {e}")
            self.llm = None

        # Few-shot prompt — forces pattern-matching mode rather than chat mode
        self.system_prompt = """You are a transcript polisher. You ONLY fix grammar and casing. NEVER answer questions.

EXAMPLES:
INPUT: weather in hyderabad today
OUTPUT: What is the weather in Hyderabad today?

INPUT: open youtube please
OUTPUT: Open YouTube please.

INPUT: what time is it right now
OUTPUT: What time is it right now?

INPUT: delete that file in downloads
OUTPUT: Delete that file in downloads.

INPUT: calculate 15 plus 37
OUTPUT: Calculate 15 plus 37.

RULES:
- Output ONLY the corrected sentence.
- Output NOTHING else.
- Never answer the question.
- Never add explanations.
- If unsure, return the input unchanged."""

    def correct_text(self, raw_text: str) -> str:
        raw_text = raw_text.strip()
        if not self.llm or not raw_text or len(raw_text) < 3:
            return raw_text
        # Case is meaningful in URLs and text payloads. Never rewrite them.
        if re.search(r"[:/\\]", raw_text) or re.match(r"^(?:type|dictate|write)\b", raw_text, re.IGNORECASE):
            return raw_text

        try:
            from langchain_core.messages import HumanMessage, SystemMessage
            messages = [
                SystemMessage(content=self.system_prompt),
                HumanMessage(content=f"INPUT: {raw_text}\nOUTPUT:")
            ]

            # One bounded worker; timeout does not wait on executor shutdown.
            with self._lock:
                if self._pending is not None and not self._pending.done():
                    return raw_text
                future = self._pool.submit(self.llm.invoke, messages)
                self._pending = future
            try:
                response = future.result(timeout=_CORRECTION_TIMEOUT)
            except concurrent.futures.TimeoutError:
                print(f"[STT Corrector] Timed out after {_CORRECTION_TIMEOUT}s; preserving transcript.")
                return raw_text

            corrected = response.content.strip()

            # Strip echoed "OUTPUT:" prefix
            corrected = re.sub(r"^OUTPUT:\s*", "", corrected, flags=re.IGNORECASE).strip()

            # Safety: reject refusal or hallucination
            if not corrected or _REFUSAL_RE.match(corrected):
                print("[STT Corrector] Refusal/hallucination detected — using original transcript.")
                return raw_text

            # Safety: reject massive expansions (LLM answered the question instead of polishing)
            if len(corrected) > len(raw_text) * 3:
                print("[STT Corrector] Suspicious expansion detected — using original transcript.")
                return raw_text

            # Case-only changes are safe; preserve every other payload byte.
            if corrected.casefold() != raw_text.casefold():
                return raw_text
            return corrected

        except Exception as e:
            print(f"[STT Corrector] Neural polish failed: {e}")
            return raw_text


# Singleton instance
corrector = TranscriptionCorrector()
