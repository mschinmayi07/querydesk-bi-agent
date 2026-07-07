"""
Local testing workaround ONLY -- not part of QueryDesk's actual architecture.

The free Gemini API tier caps requests at 20/day per model per project. To
get through Phase 4's full test set (10 business questions + adversarial
cases) in one sitting, this rotates across several separate API keys (each
on its own Google Cloud project, so each carries its own independent
free-tier quota) whenever a quota/rate-limit error is hit.

A real deployment would use a single paid-tier key, not a rotating pool of
free-tier keys -- this file exists purely to get through capstone testing
without waiting out a 24-hour quota reset, and is intentionally kept out
of agent.py so it never gets mistaken for a design decision.
"""

import os

from dotenv import load_dotenv

load_dotenv()  # self-contained: works whether or not the importer already called this

# GOOGLE_API_KEY_1, GOOGLE_API_KEY_2, ... in .env -- each key lives on its
# own Google Cloud project, so each has an independent free-tier quota.
_KEYS = []
_i = 1
while True:
    _key = os.environ.get(f"GOOGLE_API_KEY_{_i}")
    if not _key:
        break
    _KEYS.append(_key)
    _i += 1

_current_index = 0


def _is_quota_error(exc: Exception) -> bool:
    text = str(exc)
    return "429" in text or "RESOURCE_EXHAUSTED" in text or "quota" in text.lower()


def _activate(index: int) -> None:
    # google-genai's Client reads GOOGLE_API_KEY from the environment the
    # moment it's constructed. ADK re-resolves a fresh model/client per LLM
    # call (LlmAgent.canonical_model is a plain, uncached property), so
    # updating this env var before a call is enough to make it pick up the
    # new key -- no need to rebuild the agent or runner.
    os.environ["GOOGLE_API_KEY"] = _KEYS[index]
    print(f"[key_rotation] using GOOGLE_API_KEY_{index + 1} of {len(_KEYS)}")


async def call_with_key_rotation(coro_factory):
    """Runs an async call, rotating to the next GOOGLE_API_KEY_* and
    retrying on a quota/rate-limit error, until one succeeds or all are
    exhausted.

    Args:
        coro_factory: A zero-argument callable that returns a *fresh*
            coroutine each time it's called -- a coroutine object can only
            be awaited once, so a retry needs a new one, not the same one
            re-awaited.
    """
    global _current_index

    if not _KEYS:
        # No rotation pool configured (GOOGLE_API_KEY_1 etc. not set) --
        # just run once with whatever GOOGLE_API_KEY is already in .env.
        return await coro_factory()

    _activate(_current_index)
    last_error = None
    for _ in range(len(_KEYS)):
        try:
            return await coro_factory()
        except Exception as e:
            if not _is_quota_error(e):
                raise
            last_error = e
            _current_index = (_current_index + 1) % len(_KEYS)
            print(f"[key_rotation] quota hit, rotating -> GOOGLE_API_KEY_{_current_index + 1}")
            _activate(_current_index)

    raise last_error
