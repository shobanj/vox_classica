"""LLM call wrapper: retries transient failures (dropped connections, timeouts, 429/5xx) with backoff."""
import time
import litellm
from litellm import completion as _completion

litellm.suppress_debug_info = True   # hide the 'Provider List: ...' banner litellm prints on every failed call

# Errors that will not fix themselves on retry
_FATAL = (litellm.AuthenticationError, litellm.BadRequestError, litellm.NotFoundError, litellm.PermissionDeniedError)


def completion(*args, retries: int = 5, **kwargs):
    kwargs.setdefault("timeout", 300)
    for attempt in range(retries):
        try:
            return _completion(*args, **kwargs)
        except _FATAL:
            raise
        except Exception as e:
            if attempt == retries - 1:
                raise
            wait = min(60, 2 ** (attempt + 1))
            print(f"  [llm] {type(e).__name__}: {str(e)[:100]} - retry {attempt + 1}/{retries - 1} in {wait}s")
            time.sleep(wait)
