"""Providers enabled for discovery, watching and the CLI's --agent option."""
from . import antigravity, codex, pi

ADAPTERS = {'codex': codex, 'pi': pi, 'antigravity': antigravity}
