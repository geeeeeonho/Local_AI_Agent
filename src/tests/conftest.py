"""Keep test runs out of the checkout.

Off Windows the checkout is its own runtime root, so any test that writes a
log, a trace or a setting without naming a folder used to leave ``users/``,
``ollama/`` and friends inside the repository - and the next test then read
that state back. One temporary root for the whole session fixes both. Tests
that want a different root still set ``LOCAL_AI_ROOT``/``LLM_PROJECT_ROOT``
themselves, which wins as before.

``LLM_PROJECT_ROOT`` is the portable override (``LOCAL_AI_ROOT`` would outrank
the tests that point the product at their own temporary folder with it).
"""
import os
import tempfile

if not (os.environ.get("LOCAL_AI_ROOT") or os.environ.get("LLM_PROJECT_ROOT")):
    os.environ["LLM_PROJECT_ROOT"] = tempfile.mkdtemp(prefix="localai-tests-")
