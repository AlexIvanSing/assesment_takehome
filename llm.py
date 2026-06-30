"""Shared, optional Claude client.

Centralizes everything LLM-related so both the explanation layer (explain.py)
and the note interpreter (notes.py) share one code path: key check, the conda
SSL_CERT_FILE repair, the lazy import, and a single safe-fallback contract.

Contract: complete() returns Claude's text, or None on ANY problem (no key,
missing dep, network/auth error). Callers must always have a deterministic
fallback so the tool never fails because the LLM did.
"""

from __future__ import annotations

import os
import sys

# Small, fast model: our LLM tasks (rephrasing, tagging) are low-stakes.
DEFAULT_MODEL = "claude-haiku-4-5"

_warned = False


def _warn_once(reason: str) -> None:
    """Tell the user (once) why we fell back, instead of failing silently."""
    global _warned
    if not _warned:
        print(f"[warn] LLM requested but using deterministic fallback: {reason}",
              file=sys.stderr)
        _warned = True


def _ensure_ssl_certs() -> None:
    """Some conda envs set SSL_CERT_FILE to a path that no longer exists, which
    makes httpx (and the Anthropic client) raise FileNotFoundError. If that
    variable points at a missing file, repair it with certifi's bundle.
    """
    cert = os.environ.get("SSL_CERT_FILE")
    if cert and not os.path.exists(cert):
        try:
            import certifi

            os.environ["SSL_CERT_FILE"] = certifi.where()
        except ImportError:
            os.environ.pop("SSL_CERT_FILE", None)


def available() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY"))


def complete(prompt: str, max_tokens: int = 200) -> str | None:
    """Return Claude's text for a single-prompt request, or None on any failure."""
    if not available():
        _warn_once("ANTHROPIC_API_KEY not set")
        return None
    try:
        import anthropic  # imported lazily so the tool runs without the dep

        _ensure_ssl_certs()
        client = anthropic.Anthropic()
        msg = client.messages.create(
            model=DEFAULT_MODEL,
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": prompt}],
        )
        return msg.content[0].text.strip()
    except Exception as exc:
        _warn_once(f"{type(exc).__name__}: {exc}")
        return None
