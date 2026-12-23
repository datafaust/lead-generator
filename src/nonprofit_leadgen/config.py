"""Optional checkout-local settings. Never discover or execute environment files."""
import math
import os
import re
from io import StringIO
from pathlib import Path

from dotenv import dotenv_values

# This repository uses src-layout/editable installs. Wheels have no checkout .env.
_PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ENV = _PACKAGE_DIR.parents[1] / '.env' if _PACKAGE_DIR.parent.name == 'src' else None
ENV_KEYS = ('EXA_API_KEY', 'OPENROUTER_API_KEY', 'OPENROUTER_MODEL', 'OPENROUTER_PROVIDER',
            'OPENROUTER_SEARCH_ENGINE', 'OPENROUTER_FETCH_ENGINE', 'OLLAMA_MODEL',
            'LEAD_GENERATOR_DB', 'LEAD_GENERATOR_ALLOWED_HOSTS', 'LEAD_GENERATOR_PREPARATION_MODE',
            'LEAD_GENERATOR_OLLAMA_ENABLED', 'LEAD_GENERATOR_REVIEW_DIRECTORY',
            'LEAD_GENERATOR_HYBRID_BATCH_BUDGET', 'LEAD_GENERATOR_OUTREACH_MODEL',
            'LEAD_GENERATOR_OUTREACH_INPUT_USD_PER_MILLION',
            'LEAD_GENERATOR_OUTREACH_OUTPUT_USD_PER_MILLION')
MAX_ENV_BYTES = 65536


def load_project_env():
    """Load supported literal values; existing environment values always take priority."""
    try:
        explicit = os.environ.get('LEAD_GENERATOR_ENV_FILE')
        path = Path(explicit).expanduser() if explicit else PROJECT_ENV
        if path is None or not path.is_file():
            if explicit:
                raise ValueError('Configured environment file is missing')
            return
        with path.open('rb') as stream:
            raw = stream.read(MAX_ENV_BYTES + 1)
        if len(raw) > MAX_ENV_BYTES:
            raise ValueError()
        values = dotenv_values(stream=StringIO(raw.decode('utf-8-sig')), interpolate=False)
    except (OSError, UnicodeError, ValueError):
        raise ValueError('Cannot load environment file; check permissions, UTF-8 encoding and 64 KiB size limit') from None
    for key in ENV_KEYS:
        if values.get(key) is not None:
            os.environ.setdefault(key, values[key])


def allowed_hosts():
    """Exact DNS names only; leading dots would enable Flask subdomain wildcards."""
    hosts = ['localhost', '127.0.0.1', '[::1]']
    for entry in os.environ.get('LEAD_GENERATOR_ALLOWED_HOSTS', '').split(','):
        host = entry.strip().lower()
        if not host:
            continue
        if len(host) > 253 or not all(
                re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                for label in host.split('.')):
            raise ValueError('LEAD_GENERATOR_ALLOWED_HOSTS requires exact hostnames without schemes, ports or wildcards')
        if host not in hosts:
            hosts.append(host)
    return hosts


def ollama_enabled():
    value = os.environ.get('LEAD_GENERATOR_OLLAMA_ENABLED', 'true').lower()
    if value not in ('true', 'false'):
        raise ValueError('LEAD_GENERATOR_OLLAMA_ENABLED must be true or false')
    return value == 'true'


def hybrid_batch_budget():
    """Absolute hybrid ceiling in USD; historical shared-ledger spend still counts."""
    try:
        budget = float(os.environ.get('LEAD_GENERATOR_HYBRID_BATCH_BUDGET', '0.50'))
        if not math.isfinite(budget) or budget <= 0:
            raise ValueError()
    except ValueError:
        raise ValueError('invalid_hybrid_batch_budget') from None
    return budget
