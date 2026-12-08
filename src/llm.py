"""LLM call wrapper: retries transient failures (dropped connections, timeouts, 429/5xx, empty replies) with backoff,
then falls back to other FREE models.

FALLBACK_MODELS (comma-separated, in .env) lists models to try, in order, once the main model has failed. Only free
models are accepted: OpenRouter models whose id ends in ":free". Anything else is ignored with a warning, so a
fallback can never spend credits."""
import os
import time
import litellm
from litellm import completion as _completion

litellm.suppress_debug_info = True   # hide the 'Provider List: ...' banner litellm prints on every failed call

# Errors that will not fix themselves on retry
_FATAL = (litellm.AuthenticationError, litellm.BadRequestError, litellm.NotFoundError, litellm.PermissionDeniedError)

PRIMARY_ATTEMPTS = 3          # tries on the main model before moving to a fallback (when there is one)
FALLBACK_ATTEMPTS = 2         # tries on each fallback model
COOLDOWN_S = 120              # a model that failed completely is skipped for this long, so one flaky model does not
                              # cost a full round of retries on every call
STATS = {"calls": 0}          # model calls made so far, retries included (scripts print it to show what a step cost)
_down_until: dict[str, float] = {}
_warned: set[str] = set()


class _EmptyResponse(Exception):
    pass


class DailyLimitReached(BaseException):
    """The account's daily quota of free-model calls is used up: retrying or switching models cannot help.
    A BaseException on purpose: steps that catch Exception and carry on must not hide it and finish half-done."""


def _is_daily_limit(e: Exception) -> bool:
    t = str(e).lower()
    return isinstance(e, litellm.RateLimitError) and ("per-day" in t or "per day" in t or "daily" in t)


def is_free(model: str) -> bool:
    m = model.strip().lower()
    return m.startswith("openrouter/") and m.endswith(":free")


def fallback_models() -> list[str]:
    out = []
    for m in (x.strip() for x in os.getenv("FALLBACK_MODELS", "").split(",")):
        if not m:
            continue
        if is_free(m):
            out.append(m)
        elif m not in _warned:
            _warned.add(m)
            print(f"  [llm] ignoring fallback model {m}: only free OpenRouter models (':free') are allowed")
    return out


def _call(model: str, attempts: int, fast: bool, args, kwargs, give_up_on_timeout: bool = False):
    """One model, with retries. Raises the last error. A timeout means the model is stuck or overloaded, so with
    somewhere else to go it is not worth waiting out again."""
    kw = dict(kwargs, model=model)
    use_fast = fast and model.startswith("openrouter/") and os.getenv("DISABLE_REASONING", "1") != "0"
    if use_fast:
        kw["extra_body"] = {**kw.get("extra_body", {}), "reasoning": {"enabled": False}}
    for attempt in range(attempts):
        try:
            STATS["calls"] += 1
            response = _completion(*args, **kw)
            # free models sometimes answer with nothing at all (content None, or only hidden reasoning): transient
            if not response.choices or not (response.choices[0].message.content or "").strip():
                raise _EmptyResponse("the model returned an empty reply")
            return response
        except litellm.BadRequestError:
            if use_fast and "extra_body" in kw:                    # the model does not accept the reasoning switch
                kw.pop("extra_body")
                use_fast = False
                continue
            raise
        except _FATAL:
            raise
        except Exception as e:
            if _is_daily_limit(e):
                raise DailyLimitReached(
                    "OpenRouter's daily limit for free-model calls is used up (it resets at 00:00 UTC). "
                    "Run again after the reset, or add credits to raise the limit.") from e
            if attempt == attempts - 1 or (give_up_on_timeout and isinstance(e, litellm.Timeout)):
                raise
            wait = min(60, 2 ** (attempt + 1))
            print(f"  [llm] {type(e).__name__}: {str(e)[:100]} - retry {attempt + 1}/{attempts - 1} in {wait}s")
            time.sleep(wait)


def completion(*args, retries: int = 5, fast: bool = False, **kwargs):
    """litellm.completion with retries, then the free fallback models.

    fast=True is for simple extraction tasks (finding names, boundaries, terms): on OpenRouter models it asks the model
    not to spend time on hidden reasoning, which is typically 2-4x faster. DISABLE_REASONING=0 turns this off; a model
    that rejects the setting is retried without it."""
    # simple extraction calls (fast=True) normally answer in well under a minute; a long wait means a stuck model
    kwargs.setdefault("timeout", int(os.getenv("FAST_TIMEOUT", "90")) if fast else 300)
    primary = str(kwargs.get("model", ""))
    fallbacks = [m for m in fallback_models() if m != primary]
    if not fallbacks:
        return _call(primary, retries, fast, args, kwargs)

    chain = [(primary, min(retries, PRIMARY_ATTEMPTS))] + [(m, FALLBACK_ATTEMPTS) for m in fallbacks]
    now = time.time()
    live = [(m, n) for m, n in chain if _down_until.get(m, 0) <= now] or chain      # all down: try them anyway
    last = None
    for i, (model, attempts) in enumerate(live):
        try:
            response = _call(model, attempts, fast, args, kwargs, give_up_on_timeout=True)
            if model != primary:
                print(f"  [llm] answered by fallback model {model}")
            return response
        except DailyLimitReached:
            raise
        except Exception as e:
            last = e
            _down_until[model] = time.time() + COOLDOWN_S
            nxt = live[i + 1][0] if i + 1 < len(live) else None
            if nxt:
                print(f"  [llm] {model} failed ({type(e).__name__}); falling back to {nxt}")
    raise last
