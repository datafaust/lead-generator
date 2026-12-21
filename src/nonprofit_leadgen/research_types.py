"""Shared research backend contract and bounded execution settings."""
import math
import re
from dataclasses import asdict, dataclass

@dataclass(frozen=True)
class ResearchSettings:
    backend: str = 'openrouter'
    model: str = ''  # Operator selection; no permanent model default before M3.1.
    provider: str = 'OpenAI'
    search_engine: str = 'exa'
    fetch_engine: str = 'exa'
    max_searches: int = 3
    max_fetches: int = 6
    max_results: int = 4
    max_tool_calls: int = 9
    max_output_tokens: int = 6000
    max_input_bytes: int = 12000
    max_response_bytes: int = 1_000_000
    timeout: int = 180
    retries: int = 0
    request_budget: float = 0.25
    batch_budget: float = 0.75
    prompt_version: str = 'organization-research-2'
    research_as_of: str | None = None
    reasoning_effort: str | None = None

    def configuration(self):
        """Keep omitted reasoning byte-compatible with historical configurations."""
        values = asdict(self)
        if self.reasoning_effort is None:
            values.pop('reasoning_effort')
        return values

    def validate(self):
        from .research_prompts import research_prompt
        if self.reasoning_effort is not None and self.reasoning_effort not in ('none', 'low', 'medium', 'high', 'xhigh'):
            raise ValueError('unsupported reasoning effort')
        if self.prompt_version not in ('organization-research-3', 'organization-research-4', 'organization-research-5') or self.research_as_of is not None:
            research_prompt(self.prompt_version, self.research_as_of)
        if self.backend != 'openrouter':
            raise ValueError('unsupported research backend')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*', self.model):
            raise ValueError('select an explicit model ID (OPENROUTER_MODEL or --model)')
        if not re.fullmatch(r'[A-Za-z0-9 ._-]{1,80}', self.provider):
            raise ValueError('invalid provider')
        if self.search_engine not in ('exa', 'parallel', 'perplexity') or self.fetch_engine not in ('exa', 'parallel', 'openrouter'):
            raise ValueError('unsupported bounded search/fetch engine')
        for name, low, high in [('max_searches',1,10), ('max_fetches',1,15), ('max_results',1,10),
                ('max_tool_calls',1,30), ('max_output_tokens',1000,16000), ('max_input_bytes',1000,20000),
                ('max_response_bytes',10000,2_000_000), ('timeout',10,300), ('retries',0,2)]:
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError('invalid research limit: ' + name)
        if any(type(v) not in (int,float) or not math.isfinite(v) or v <= 0 or v > 20 for v in (self.request_budget, self.batch_budget)):
            raise ValueError('invalid research budget')
        if self.batch_budget < self.request_budget:
            raise ValueError('batch budget must cover one request reservation')
        return self


@dataclass
class ResearchResult:
    dossier: dict
    citations: list
    metrics: dict
    diagnostics: dict | None = None


class ResearchError(ValueError):
    def __init__(self, code, *, uncertain=False, metrics=None, diagnostics=None):
        super().__init__(code)
        self.uncertain = uncertain
        self.metrics = metrics or {}
        self.diagnostics = diagnostics
