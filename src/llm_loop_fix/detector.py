"""Multi-mode repetition loop, ceiling truncation, and tail degeneration detector."""

import re
import hashlib
import json
from dataclasses import asdict, dataclass, replace
from typing import Any, List, Optional, Sequence, Set

from .records import BatchLimits, DatasetManifest, EvaluationProfile, EvaluationRunIdentity, GenerationHealth, GenerationRecord, RepetitionObservation, RepetitionSpan, SampleKey, TokenTailObservation, _observe_thinking, _token_ids_sha256, pair_generation_records, record_to_json


@dataclass
class LoopAnalysis:
    """Result of analyzing a token sequence for pathological repetition or truncation."""

    is_looping: bool
    onset_index: Optional[int]
    period_length: Optional[int]
    repeat_count: int
    loop_ratio: float
    failure_mode: str = "clean"  # "clean", "ngram_loop", "cap_truncation", "whitespace_tail"
    hit_token_cap: bool = False
    has_whitespace_tail: bool = False


@dataclass(frozen=True)
class RepetitionSpec:
    min_period: int = 3
    max_period: int = 48
    min_repeats: int = 3
    max_tokens: int = 4096
    algorithm: str = "greedy-exact-tandem-v1"

    def __post_init__(self) -> None:
        for value in (self.min_period, self.max_period, self.min_repeats, self.max_tokens):
            if type(value) is not int or value < 1:
                raise ValueError("Repetition limits must be positive integers")
        if self.min_period > self.max_period or self.max_period > 48 or self.min_repeats < 2 or self.max_tokens > 32768 or self.min_period * self.min_repeats > self.max_tokens:
            raise ValueError("Unsupported or inconsistent repetition scan limits")
        if self.algorithm != "greedy-exact-tandem-v1":
            raise ValueError("Unsupported repetition observation algorithm")

    @property
    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def observe_token_repetition(generation: GenerationRecord, spec: RepetitionSpec) -> RepetitionObservation:
    """Report bounded exact tandem spans, not pathological-loop or utility labels."""
    if not isinstance(generation, GenerationRecord) or not isinstance(spec, RepetitionSpec):
        raise ValueError("Repetition observation requires immutable generation and spec")
    tokens = generation.generated_token_ids
    token_count = len(tokens)
    token_digest = _token_ids_sha256(tokens)
    if generation.finish_reason in ("cancelled", "error"):
        return RepetitionObservation(spec.sha256, token_count, "unavailable", reason="backend_failure", token_ids_sha256=token_digest)
    if token_count > spec.max_tokens:
        return RepetitionObservation(spec.sha256, token_count, "unavailable", reason="token_budget_exceeded", token_ids_sha256=token_digest)
    spans = []
    start = 0
    while start + spec.min_period * spec.min_repeats <= token_count:
        max_period = min(spec.max_period, (token_count - start) // spec.min_repeats)
        for period in range(spec.min_period, max_period + 1):
            pattern = tokens[start:start + period]
            end = start + period
            repeats = 1
            while end + period <= token_count and tokens[end:end + period] == pattern:
                repeats += 1
                end += period
            if repeats >= spec.min_repeats:
                spans.append(RepetitionSpan(start, end, period, repeats))
                start = end
                break
        else:
            start += 1
    return RepetitionObservation(spec.sha256, token_count, "complete", tuple(spans), token_ids_sha256=token_digest)


@dataclass(frozen=True)
class TokenTailSpec:
    """Declared tokenizer token classes; empirical use requires mapping review."""

    tokenizer_repo: str
    tokenizer_revision: str
    whitespace_token_ids: tuple[int, ...]
    eos_token_ids: tuple[int, ...]
    min_run_tokens: int = 16
    max_tokens: int = 4096
    algorithm: str = "declared-whitespace-tail-v1"

    def __post_init__(self) -> None:
        if not isinstance(self.tokenizer_repo, str) or not self.tokenizer_repo.strip() or not isinstance(self.tokenizer_revision, str) or re.fullmatch(r"[0-9a-f]{40}", self.tokenizer_revision) is None:
            raise ValueError("Token-tail spec requires a pinned tokenizer identity")
        for name in ("whitespace_token_ids", "eos_token_ids"):
            values = getattr(self, name)
            if not isinstance(values, tuple) or any(type(value) is not int or value < 0 for value in values) or len(set(values)) != len(values):
                raise ValueError("Token-tail vocabulary must be immutable unique nonnegative IDs")
            object.__setattr__(self, name, tuple(sorted(values)))
        if not self.whitespace_token_ids or set(self.whitespace_token_ids) & set(self.eos_token_ids):
            raise ValueError("Whitespace classes must be declared and disjoint from EOS")
        if type(self.min_run_tokens) is not int or type(self.max_tokens) is not int or not 1 <= self.min_run_tokens <= self.max_tokens <= 32768:
            raise ValueError("Token-tail limits must be positive bounded integers")
        if self.algorithm != "declared-whitespace-tail-v1":
            raise ValueError("Unsupported token-tail observation algorithm")

    @property
    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def observe_token_tail(generation: GenerationRecord, spec: TokenTailSpec) -> TokenTailObservation:
    """Observe a declared token-class suffix, not task correctness or degeneration."""
    if not isinstance(generation, GenerationRecord) or not isinstance(spec, TokenTailSpec):
        raise ValueError("Token-tail observation requires immutable generation and spec")
    tokens = generation.generated_token_ids
    token_count = len(tokens)
    token_digest = _token_ids_sha256(tokens)
    if generation.finish_reason in ("cancelled", "error"):
        return TokenTailObservation(spec.sha256, token_digest, token_count, "unavailable", reason="backend_failure")
    if token_count > spec.max_tokens:
        return TokenTailObservation(spec.sha256, token_digest, token_count, "unavailable", reason="token_budget_exceeded")
    eos_excluded = bool(tokens and generation.finish_reason == "stop" and tokens[-1] in spec.eos_token_ids)
    end = token_count - int(eos_excluded)
    start = end
    whitespace_ids = frozenset(spec.whitespace_token_ids)
    while start > 0 and tokens[start - 1] in whitespace_ids:
        start -= 1
    return TokenTailObservation(spec.sha256, token_digest, token_count, "complete", start, end, end - start >= spec.min_run_tokens, eos_excluded)


def observe_generation_health(
    generation: GenerationRecord, *, thinking_required: bool, repetition_spec: RepetitionSpec | None = None,
    tail_spec: TokenTailSpec | None = None, profile: EvaluationProfile | None = None
) -> GenerationHealth:
    """Observe finish/framing and optional exact repetition, not pathological loops."""
    if profile is not None:
        if not isinstance(profile, EvaluationProfile) or generation.profile_id != profile.sha256 or thinking_required != profile.thinking:
            raise ValueError("Generation health requires the exact evaluation profile/thinking contract")
        if len(generation.generated_token_ids) > profile.max_new_tokens or generation.prompt_tokens + len(generation.generated_token_ids) > profile.max_model_len:
            raise ValueError("Generation health input exceeds the declared profile token envelope")
    if tail_spec is not None:
        if not isinstance(tail_spec, TokenTailSpec) or profile is None:
            raise ValueError("Token-tail health requires a declared spec and evaluation profile")
        if (tail_spec.tokenizer_repo, tail_spec.tokenizer_revision, tail_spec.eos_token_ids) != (profile.tokenizer_repo, profile.tokenizer_revision, tuple(sorted(profile.eos_token_ids))):
            raise ValueError("Token-tail tokenizer/EOS identity does not match the profile")
    thinking = _observe_thinking(generation.generated_text, thinking_required, generation.thinking_open_from_prompt)
    repetition = observe_token_repetition(generation, repetition_spec) if repetition_spec is not None else None
    detected = bool(repetition.spans) if repetition is not None and repetition.status == "complete" else None
    token_tail = replace(observe_token_tail(generation, tail_spec), profile_sha256=profile.sha256) if tail_spec is not None else None
    version = "finish-thinking-patterns-v3" if token_tail is not None else "finish-thinking-repetition-v2" if repetition is not None else "finish-thinking-v1"
    return GenerationHealth(generation.finish_reason == "length", thinking, repetition_detected=detected, observation_version=version, repetition=repetition, token_tail=token_tail)


@dataclass(frozen=True)
class NoEditDiagnosis:
    outcome: str
    dataset_sha256: str
    profile_sha256: str
    evidence_sha256: str
    sample_keys: tuple[SampleKey, ...]
    reasons: tuple[str, ...]
    cap_hits: int

    def __post_init__(self) -> None:
        if self.outcome not in ("no_patch", "insufficient_evidence"):
            raise ValueError("Diagnosis cannot report an accepted repair")
        for digest in (self.dataset_sha256, self.profile_sha256, self.evidence_sha256):
            if not isinstance(digest, str) or len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
                raise ValueError("Diagnosis requires canonical identity digests")
        if not isinstance(self.sample_keys, tuple) or not self.sample_keys or any(not isinstance(key, SampleKey) for key in self.sample_keys) or self.sample_keys != tuple(sorted(set(self.sample_keys))):
            raise ValueError("Diagnosis requires immutable complete unique ordered sample keys")
        if not isinstance(self.reasons, tuple) or not self.reasons or any(not isinstance(reason, str) or not reason.strip() for reason in self.reasons) or self.reasons != tuple(sorted(set(self.reasons))):
            raise ValueError("Diagnosis requires immutable ordered reasons")
        if type(self.cap_hits) is not int or not 0 <= self.cap_hits <= len(self.sample_keys):
            raise ValueError("Diagnosis cap count is invalid")

    @property
    def scope(self) -> str:
        return "recorded_evidence_only"

    @property
    def localization_authorized(self) -> bool:
        return False


def diagnose_generation_batch(
    run_identity: EvaluationRunIdentity, generations: Sequence[GenerationRecord], *, candidate_id: str,
    expected_prompt_contexts: dict[str, tuple[tuple[int, ...], bool]] | None = None,
    limits: BatchLimits | None = None,
) -> NoEditDiagnosis:
    if limits is not None and type(limits) is not BatchLimits:
        raise ValueError("Batch diagnosis limits must be a BatchLimits instance")
    if not isinstance(run_identity, EvaluationRunIdentity):
        raise ValueError("Batch diagnosis requires a frozen run declaration")
    if any(item.role not in ("diagnostic", "development") for item in run_identity.dataset.items):
        raise ValueError("Batch diagnosis must not select using protected dataset roles")
    max_samples = 128 if limits is None else limits.max_samples
    if type(generations) not in (tuple, list) or not 0 < len(generations) <= max_samples or len(run_identity.expected_keys) > max_samples:
        raise ValueError(f"Batch diagnosis requires at most {max_samples} complete plain records")
    records = run_identity.validate_generations(generations, candidate_id=candidate_id,
                                               expected_prompt_contexts=expected_prompt_contexts,
                                               limits=limits)
    return diagnose_generation_records(records, dataset=run_identity.dataset, profile=run_identity.profile,
                                       run_identity=run_identity, limits=limits)


def diagnose_generation_records(
    generations: Sequence[GenerationRecord], *, dataset: DatasetManifest, profile: EvaluationProfile,
    run_identity: EvaluationRunIdentity | None = None,
    limits: BatchLimits | None = None,
) -> NoEditDiagnosis:
    """Abstain from recorded channels; this is not calibrated repair evidence."""
    if limits is not None and type(limits) is not BatchLimits:
        raise ValueError("Diagnosis limits must be a BatchLimits instance")
    if not isinstance(dataset, DatasetManifest) or not isinstance(profile, EvaluationProfile):
        raise ValueError("Diagnosis requires frozen dataset/profile declarations")
    if any(item.role not in ("diagnostic", "development") for item in dataset.items):
        raise ValueError("Diagnosis must not select using protected dataset roles")
    if run_identity is not None and (not isinstance(run_identity, EvaluationRunIdentity) or run_identity.dataset.sha256 != dataset.sha256 or run_identity.profile.sha256 != profile.sha256):
        raise ValueError("Diagnosis dataset/profile does not match the frozen evaluation run")
    max_samples = 128 if limits is None else limits.max_samples
    max_gen_tokens = 32768 if limits is None else limits.max_total_tokens
    max_text_bytes = 1048576 if limits is None else limits.max_total_text_bytes
    if not isinstance(generations, Sequence) or len(dataset.items) * profile.samples_per_item > max_samples or len(generations) > max_samples:
        raise ValueError("Diagnosis requires a bounded record sequence")
    expected = tuple(SampleKey(item.item_id, index, profile.sampling_seed)
                     for item in dataset.items for index in range(profile.samples_per_item))
    pairs = pair_generation_records(generations, generations, expected_keys=expected)
    records = tuple(original for original, _ in pairs)
    total_gen_tokens = 0
    total_text_chars = 0
    total_text_bytes = 0
    for record in records:
        total_gen_tokens += len(record.generated_token_ids)
        total_text_chars += len(record.generated_text)
        total_text_bytes += len(record.generated_text.encode("utf-8"))
        if total_gen_tokens > max_gen_tokens or total_text_chars > max_text_bytes or total_text_bytes > max_text_bytes:
            raise ValueError("Diagnosis exceeds its token/text envelope")
    items_by_id = {item.item_id: item for item in dataset.items}
    reasons = set()
    hasher = hashlib.sha256(b"[")
    for idx, record in enumerate(records):
        if run_identity is not None:
            run_identity.validate_generation(items_by_id[record.key.item_id], record)
        if record.profile_id != profile.sha256 or record.prompt_tokens > profile.max_model_len - profile.max_new_tokens:
            raise ValueError("Diagnosis generation/profile identity or token envelope mismatch")
        observed = observe_generation_health(record, thinking_required=profile.thinking, profile=profile)
        health = record.health
        if health is None:
            reasons.add("health_unavailable")
        else:
            if health.cap_hit != observed.cap_hit or health.thinking != observed.thinking:
                raise ValueError("Diagnosis health does not match actual framing")
            if health.thinking.required and (health.thinking.closure_complete is not True or health.thinking.malformed is not False):
                reasons.add("thinking_framing_incomplete_or_unavailable")
            if health.repetition is None or health.repetition.status != "complete" or health.token_tail is None or health.token_tail.status != "complete":
                reasons.add("pattern_observations_unavailable")
            if health.repetition_detected is True:
                reasons.add("literal_repetition_observed")
            if health.token_tail is not None and health.token_tail.meets_threshold is True:
                reasons.add("declared_tail_observed")
            if health.tail_degeneration_detected is True:
                reasons.add("reported_tail_degeneration")
        quality = record.quality
        if quality is None:
            reasons.add("quality_unavailable")
        else:
            if quality.extractor_id != profile.extraction_version or quality.grader_id != f"{profile.grader}@{profile.grader_version}":
                raise ValueError("Diagnosis quality/profile identity mismatch")
            if quality.grader_status != "graded" or quality.correctness is None:
                reasons.add("quality_unavailable")
            elif quality.correctness is not True or quality.usability != "usable":
                reasons.add("recorded_task_quality_failure")
        if record.finish_reason in ("cancelled", "error"):
            reasons.add("backend_failure")
        if idx > 0:
            hasher.update(b",")
        hasher.update(record_to_json(record).encode("ascii"))
    hasher.update(b"]")
    evidence = hasher.hexdigest()
    return NoEditDiagnosis(
        "insufficient_evidence" if reasons else "no_patch", dataset.sha256, profile.sha256, evidence,
        tuple(record.key for record in records), tuple(sorted(reasons)) or ("no_recorded_task_framing_or_literal_pattern_failure",),
        sum(record.finish_reason == "length" for record in records),
    )


def detect_loop_onset(
    token_ids: Sequence[int],
    min_ngram: int = 3,
    max_ngram: int = 48,
    min_repeats: int = 3,
    tail_window: int = 160,
    max_new_tokens: Optional[int] = None,
    eos_token_ids: Optional[Set[int]] = None,
    whitespace_token_ids: Optional[Set[int]] = None,
    whitespace_tail_threshold: int = 16,
) -> LoopAnalysis:
    """Detect whether a token sequence enters a repetitive loop, hits token cap, or degenerates.

    Classifies trajectories into:
      - `whitespace_tail`: Pathological run of whitespace/control tokens at the end of generation.
      - `ngram_loop`: Contiguous periodic block or high-density tail n-gram recurrence.
      - `cap_truncation`: Reached `max_new_tokens` without emitting an EOS token.
      - `clean`: Productive generation that terminated normally.
    """
    n = len(token_ids)
    if n == 0:
        return LoopAnalysis(
            is_looping=False,
            onset_index=None,
            period_length=None,
            repeat_count=1,
            loop_ratio=0.0,
            failure_mode="clean",
        )

    hit_cap = bool(
        max_new_tokens is not None
        and n >= max_new_tokens
        and (not eos_token_ids or token_ids[-1] not in eos_token_ids)
    )

    # 0. Check for whitespace / single-token tail degeneration (e.g. from over-scaled alpha)
    if whitespace_token_ids and n >= whitespace_tail_threshold:
        tail_run = 0
        for tok in reversed(token_ids):
            if tok in whitespace_token_ids:
                tail_run += 1
            else:
                break
        if tail_run >= whitespace_tail_threshold:
            onset = n - tail_run
            return LoopAnalysis(
                is_looping=True,
                onset_index=onset,
                period_length=1,
                repeat_count=tail_run,
                loop_ratio=round(tail_run / max(1, n), 4),
                failure_mode="whitespace_tail",
                hit_token_cap=hit_cap,
                has_whitespace_tail=True,
            )

    if n >= min_ngram * min_repeats:
        best_onset: Optional[int] = None
        best_period: Optional[int] = None
        best_repeats: int = 1

        # 1. Contiguous periodic block detection: [A][A][A]...
        max_k = min(max_ngram, n // min_repeats)
        for k in range(min_ngram, max_k + 1):
            i = 0
            while i <= n - k * min_repeats:
                pattern = token_ids[i : i + k]
                repeats = 1
                pos = i + k
                while pos + k <= n and list(token_ids[pos : pos + k]) == list(pattern):
                    repeats += 1
                    pos += k
                if repeats >= min_repeats:
                    if best_onset is None or i < best_onset:
                        best_onset = i
                        best_period = k
                        best_repeats = repeats
                    break
                i += 1

        if best_onset is not None:
            loop_tokens = n - best_onset
            return LoopAnalysis(
                is_looping=True,
                onset_index=best_onset,
                period_length=best_period,
                repeat_count=best_repeats,
                loop_ratio=round(loop_tokens / max(1, n), 4),
                failure_mode="ngram_loop",
                hit_token_cap=hit_cap,
            )

        # 2. Non-contiguous n-gram flood in the tail window (e.g. reasoning loop variations)
        start_scan = max(0, n - tail_window)
        tail = list(token_ids[start_scan:])
        if len(tail) >= min_ngram * min_repeats:
            ngram_positions: dict[tuple[int, ...], List[int]] = {}
            for idx in range(len(tail) - min_ngram + 1):
                gram = tuple(tail[idx : idx + min_ngram])
                ngram_positions.setdefault(gram, []).append(start_scan + idx)

            for _gram, positions in ngram_positions.items():
                if len(positions) >= min_repeats + 1:
                    onset = positions[0]
                    avg_period = int(
                        round(
                            (positions[-1] - positions[0])
                            / max(1, len(positions) - 1)
                        )
                    )
                    return LoopAnalysis(
                        is_looping=True,
                        onset_index=onset,
                        period_length=max(min_ngram, avg_period),
                        repeat_count=len(positions),
                        loop_ratio=round((n - onset) / max(1, n), 4),
                        failure_mode="ngram_loop",
                        hit_token_cap=hit_cap,
                    )

    # 3. Token-ceiling truncation (e.g. unclosed thinking block running out of budget)
    if hit_cap:
        onset = max(0, n - min(tail_window, max(1, n // 2)))
        return LoopAnalysis(
            is_looping=True,
            onset_index=onset,
            period_length=None,
            repeat_count=1,
            loop_ratio=round((n - onset) / max(1, n), 4),
            failure_mode="cap_truncation",
            hit_token_cap=True,
        )

    return LoopAnalysis(
        is_looping=False,
        onset_index=None,
        period_length=None,
        repeat_count=1,
        loop_ratio=0.0,
        failure_mode="clean",
        hit_token_cap=False,
    )


# ---------------------------------------------------------------------------
# WP14: 3-mode multi-turn coding-agent loop detector
# ---------------------------------------------------------------------------

AGENT_LOOP_SCHEMA = "llm-loop-fix/agent-loop-observation/1"

_PYTHON_ONELINER_RE = re.compile(
    r"(?:^|[;&|]\s*|\s)(?:python3?|py)\s+(?:-[a-zA-Z]*c\b|(?:-\s*)?<<)",
    re.IGNORECASE,
)
_XML_TOOL_LEAK_RE = re.compile(
    r"</(?:parameter|function|tool_call)>|<tool_call>|<function=|<parameter=|\[TOOL_CALLS\]",
    re.IGNORECASE,
)
_IDENT_COUNTER_RE = re.compile(r"([a-z_][a-z0-9_]*?)\d+\b")
_PYTEST_VERIFY_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:python3?\s+-m\s+)?(?:pytest|unittest)\b",
    re.IGNORECASE,
)
_ERROR_LINE_RE = re.compile(
    r"(Traceback \(most recent call last\)|"
    r"\b(?:SyntaxError|IndentationError|TabError|NameError|TypeError|ValueError|"
    r"AttributeError|KeyError|IndexError|FileNotFoundError|ModuleNotFoundError|"
    r"ImportError|AssertionError|ZeroDivisionError|RuntimeError|OSError)\b|"
    r"command not found|No such file or directory|Permission denied|syntax error near)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AgentLoopConfig:
    """Thresholds for 3-mode multi-turn coding-agent loop detection."""

    min_paragraph_chars: int = 100
    long_verbatim_paragraph_chars: int = 200
    paragraph_similarity_threshold: float = 0.85
    verbatim_paragraph_similarity_threshold: float = 0.95
    min_paragraph_repeats: int = 3
    min_long_period_words: int = 18
    max_long_period_words: int = 256
    verbatim_long_period_words: int = 48
    min_tight_period_words: int = 4
    min_tight_period_repeats: int = 8
    tool_window: int = 8
    min_identical_tool_calls: int = 3
    tool_similarity_threshold: float = 0.90
    min_failing_bash_retries: int = 3
    bash_similarity_threshold: float = 0.72

    def __post_init__(self) -> None:
        if self.min_paragraph_chars < 20 or self.long_verbatim_paragraph_chars < self.min_paragraph_chars:
            raise ValueError("Invalid paragraph character thresholds")
        if not (0.0 < self.paragraph_similarity_threshold <= 1.0):
            raise ValueError("paragraph_similarity_threshold must be in (0, 1]")
        if not (0.0 < self.verbatim_paragraph_similarity_threshold <= 1.0):
            raise ValueError("verbatim_paragraph_similarity_threshold must be in (0, 1]")
        if self.min_paragraph_repeats < 2:
            raise ValueError("min_paragraph_repeats must be >= 2")
        if self.min_long_period_words < 4 or self.max_long_period_words < self.min_long_period_words:
            raise ValueError("Invalid long-period word bounds")
        if self.min_tight_period_words < 2 or self.min_tight_period_repeats < 4:
            raise ValueError("Invalid tight-period loop bounds")
        if self.tool_window < 2 or self.min_identical_tool_calls < 2 or self.min_failing_bash_retries < 2:
            raise ValueError("Invalid multi-turn tool loop thresholds")


@dataclass(frozen=True)
class TurnToolCall:
    """Single tool invocation emitted by the assistant during an agent turn."""

    tool_name: str
    arguments: dict[str, Any]
    call_id: str = ""


@dataclass(frozen=True)
class TurnToolResult:
    """Execution result corresponding to a TurnToolCall."""

    tool_name: str
    call_id: str = ""
    exit_code: int = 0
    ok: bool = True
    output: str = ""
    workspace_fingerprint_before: str = ""
    workspace_fingerprint_after: str = ""


@dataclass(frozen=True)
class AgentTurnRecord:
    """Normalized turn snapshot inspected by the 3-mode agent loop detector."""

    turn_index: int
    assistant_content: str = ""
    reasoning_content: str = ""
    tool_calls: tuple[TurnToolCall, ...] = ()
    tool_results: tuple[TurnToolResult, ...] = ()


@dataclass(frozen=True)
class AgentLoopObservation:
    """Structured multi-mode loop observation for a multi-turn coding episode."""

    is_looping: bool
    primary_mode: str = "clean"
    detected_modes: tuple[str, ...] = ()
    onset_turn_index: Optional[int] = None
    evidence: tuple[str, ...] = ()
    paragraph_repeat_count: int = 0
    identical_tool_call_count: int = 0
    failing_bash_retry_count: int = 0
    is_python_oneliner_loop: bool = False
    xml_tool_call_leak_count: int = 0
    malformed_tool_call_count: int = 0
    schema_version: str = AGENT_LOOP_SCHEMA

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _word_tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+|[^\s\w]", text.lower())


def _loop_norm_tokens(text: str) -> list[str]:
    """Tokenize while collapsing trailing counter digits on identifiers (e.g. clean10 -> clean#)."""
    raw = _word_tokens(text)
    return [_IDENT_COUNTER_RE.sub(r"\1#", tok) if tok[0].isalpha() or tok[0] == "_" else tok for tok in raw]


def _unescape_payload_newlines(text: str) -> str:
    if "\\n" in text and "\n" not in text[:512]:
        return text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t")
    return text


def _extract_tool_payload_texts(arguments: dict[str, Any]) -> list[str]:
    payloads: list[str] = []
    if not isinstance(arguments, dict):
        return payloads
    raw_invalid = arguments.get("_raw_invalid_json")
    if isinstance(raw_invalid, str) and raw_invalid:
        payloads.append(_unescape_payload_newlines(raw_invalid))
    for key, val in arguments.items():
        if key == "_raw_invalid_json":
            continue
        if isinstance(val, str) and len(val) >= 160:
            payloads.append(_unescape_payload_newlines(val))
    return payloads


def _has_xml_tool_call_leak(arguments: dict[str, Any]) -> bool:
    if not isinstance(arguments, dict):
        return False
    for val in arguments.values():
        if isinstance(val, str) and _XML_TOOL_LEAK_RE.search(val):
            return True
    return False


def _shingles(tokens: Sequence[str], n: int = 3) -> set[tuple[str, ...]]:
    if not tokens:
        return set()
    if len(tokens) < n:
        return {tuple(tokens)}
    return {tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


def _jaccard(a: set[Any], b: set[Any]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def _normalize_bash_command(command: str) -> str:
    text = command.strip()
    # Collapse whitespace and normalize quote styles so minor quoting retries still match
    text = text.replace('"', "'")
    text = re.sub(r"\s+", " ", text)
    return text.lower()


def _is_python_oneliner_command(command: str) -> bool:
    return bool(_PYTHON_ONELINER_RE.search(command))


def _is_verification_command(command: str) -> bool:
    return bool(_PYTEST_VERIFY_RE.search(command))


def _extract_error_signature(output: str, exit_code: int) -> str:
    if not output.strip():
        return f"exit:{exit_code}:empty"
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    matched = [line for line in lines if _ERROR_LINE_RE.search(line)]
    focus = matched[-1] if matched else lines[-1]
    focus = re.sub(r"line \d+", "line N", focus)
    focus = re.sub(r"0x[0-9a-fA-F]+", "0xADDR", focus)
    focus = _normalize_ws(focus)[:140]
    return f"exit:{exit_code}:{focus}"


def _bash_result_failed(command: str, result: Optional[TurnToolResult]) -> bool:
    if result is None:
        return False
    if result.exit_code != 0 or not result.ok:
        return True
    if _ERROR_LINE_RE.search(result.output or ""):
        return True
    # A python -c one-liner that prints nothing and changes no workspace file is a no-op failure
    if (
        _is_python_oneliner_command(command)
        and result.workspace_fingerprint_before
        and result.workspace_fingerprint_before == result.workspace_fingerprint_after
        and not (result.output or "").strip()
    ):
        return True
    return False


def detect_intra_turn_paragraph_loop(
    text: str,
    config: AgentLoopConfig = AgentLoopConfig(),
) -> tuple[bool, str, int, str]:
    """Detect paragraph-scale, long-span, or tight-oscillation repetition inside one turn.

    Returns ``(is_looping, mode, repeat_count, evidence)``.
    """
    if not text or len(text) < config.min_paragraph_chars * 2:
        return False, "clean", 0, ""

    # 1. Paragraph-level check (blank-line delimited blocks)
    raw_paragraphs = [p.strip() for p in re.split(r"\n\s*\n+", text) if p.strip()]
    norm_paragraphs: list[tuple[str, set[tuple[str, ...]]]] = []
    for para in raw_paragraphs:
        norm = _normalize_ws(para)
        if len(norm) >= config.min_paragraph_chars:
            norm_paragraphs.append((norm, _shingles(_loop_norm_tokens(norm), 3)))

    if len(norm_paragraphs) >= 2:
        # 1a. Consecutive near-identical or verbatim-long paragraphs
        run = 1
        max_run = 1
        for idx in range(1, len(norm_paragraphs)):
            prev_text, prev_shingles = norm_paragraphs[idx - 1]
            cur_text, cur_shingles = norm_paragraphs[idx]
            sim = _jaccard(prev_shingles, cur_shingles)
            if sim >= config.paragraph_similarity_threshold:
                run += 1
                if run > max_run:
                    max_run = run
                if (
                    sim >= config.verbatim_paragraph_similarity_threshold
                    and min(len(prev_text), len(cur_text)) >= config.long_verbatim_paragraph_chars
                ):
                    return (
                        True,
                        "paragraph_repeat",
                        run,
                        f"consecutive verbatim paragraph repeat (chars={len(cur_text)}, sim={sim:.2f})",
                    )
                if run >= config.min_paragraph_repeats:
                    return (
                        True,
                        "paragraph_repeat",
                        run,
                        f"consecutive paragraph repeat x{run} (sim={sim:.2f})",
                    )
            else:
                run = 1

        # 1b. Non-consecutive paragraph flood inside the same turn
        for i in range(len(norm_paragraphs)):
            _, sh_i = norm_paragraphs[i]
            matches = 1
            for j in range(i + 1, len(norm_paragraphs)):
                if _jaccard(sh_i, norm_paragraphs[j][1]) >= config.paragraph_similarity_threshold:
                    matches += 1
            if matches >= config.min_paragraph_repeats:
                return (
                    True,
                    "paragraph_repeat",
                    matches,
                    f"repeated paragraph x{matches} within single turn",
                )

    # 2. Long-span & tight-oscillation word tandem repeat (catches repeated blocks without
    # blank lines, counter-incrementing code loops, and tight JSON/XML key oscillations).
    words = _loop_norm_tokens(text)
    n_words = len(words)
    if n_words >= config.min_tight_period_words * config.min_tight_period_repeats:
        anchor_positions: dict[tuple[str, str, str], list[int]] = {}
        for idx in range(n_words - 2):
            anchor = (words[idx], words[idx + 1], words[idx + 2])
            prev_list = anchor_positions.setdefault(anchor, [])
            for prev_pos in reversed(prev_list[-8:]):
                period = idx - prev_pos
                if period < config.min_tight_period_words or period > config.max_long_period_words:
                    continue
                if prev_pos + period * 2 > n_words:
                    continue
                block = words[prev_pos : prev_pos + period]
                if words[idx : idx + period] != block:
                    continue
                # Count consecutive exact repeats starting at prev_pos
                repeats = 2
                pos = prev_pos + period * 2
                while pos + period <= n_words and words[pos : pos + period] == block:
                    repeats += 1
                    pos += period
                if period < config.min_long_period_words:
                    if repeats >= config.min_tight_period_repeats and period * repeats >= 48:
                        return (
                            True,
                            "long_span_repeat",
                            repeats,
                            f"tight tandem repeat (period={period} words, repeats={repeats})",
                        )
                elif repeats >= 3 or (repeats >= 2 and period >= config.verbatim_long_period_words):
                    return (
                        True,
                        "long_span_repeat",
                        repeats,
                        f"long-span tandem repeat (period={period} words, repeats={repeats})",
                    )
            prev_list.append(idx)

    return False, "clean", 0, ""


def detect_agent_episode_loop(
    turns: Sequence[AgentTurnRecord],
    config: AgentLoopConfig = AgentLoopConfig(),
) -> AgentLoopObservation:
    """Inspect a multi-turn coding-agent episode for all 3 loop failure modes.

    Modes:
    1. ``paragraph_repeat`` / ``long_span_repeat``: intra-turn paragraph, >48-token, or
       tool-call payload echo (including counter-incrementing and tight JSON/XML loops).
    2. ``identical_tool_call``: repeated identical/near-identical tool invocations without workspace progress.
    3. ``failing_bash_retry``: repeated failing bash / ``python -c`` / ``python3 <<`` retries.
    """
    detected_modes: list[str] = []
    evidence: list[str] = []
    onset_turn: Optional[int] = None
    max_para_repeats = 0
    max_tool_repeats = 0
    max_bash_retries = 0
    python_oneliner_loop = False
    xml_leak_count = 0
    malformed_call_count = 0

    # Rolling histories:
    # tool_history entries: (turn_index, tool_name, canonical_args, shingles, ws_before)
    tool_history: list[tuple[int, str, str, set[tuple[str, ...]], str]] = []
    # failing_bash_history entries: (turn_index, norm_cmd, cmd_shingles, err_sig, is_py_oneliner, ws_before)
    failing_bash_history: list[tuple[int, str, set[tuple[str, ...]], str, bool, str]] = []

    def _record_mode(mode: str, turn_idx: int, reason: str) -> None:
        nonlocal onset_turn
        if mode not in detected_modes:
            detected_modes.append(mode)
        if onset_turn is None or turn_idx < onset_turn:
            onset_turn = turn_idx
        evidence.append(f"turn {turn_idx}: {reason}")

    for turn in turns:
        t_idx = turn.turn_index

        # Mode 1: Intra-turn paragraph / long-span repetition across reasoning, content, and tool payloads
        intra_chunks: list[tuple[str, str]] = []
        if turn.reasoning_content:
            intra_chunks.append(("reasoning", turn.reasoning_content))
        if turn.assistant_content:
            intra_chunks.append(("assistant", turn.assistant_content))
        for call in turn.tool_calls:
            for payload in _extract_tool_payload_texts(call.arguments):
                intra_chunks.append((f"tool:{call.tool_name}", payload))

        for label, chunk in intra_chunks:
            looped, mode, count, detail = detect_intra_turn_paragraph_loop(chunk, config=config)
            if looped:
                max_para_repeats = max(max_para_repeats, count)
                _record_mode(mode, t_idx, f"[{label}] {detail}")
                break

        # Track XML / Mistral [TOOL_CALLS] tool-call leaks and malformed JSON tool calls as diagnostics
        if (
            (isinstance(turn.assistant_content, str) and bool(_XML_TOOL_LEAK_RE.search(turn.assistant_content)))
            or any(_has_xml_tool_call_leak(call.arguments) for call in turn.tool_calls)
        ):
            xml_leak_count += 1
        for call in turn.tool_calls:
            if isinstance(call.arguments, dict) and "_raw_invalid_json" in call.arguments:
                malformed_call_count += 1

        # Map tool results by call_id (fallback positional order)
        results_by_id: dict[str, TurnToolResult] = {
            res.call_id: res for res in turn.tool_results if res.call_id
        }

        for call_pos, call in enumerate(turn.tool_calls):
            result: Optional[TurnToolResult] = None
            if call.call_id and call.call_id in results_by_id:
                result = results_by_id[call.call_id]
            elif call_pos < len(turn.tool_results):
                result = turn.tool_results[call_pos]

            ws_before = result.workspace_fingerprint_before if result else ""
            canonical_args = json.dumps(call.arguments, sort_keys=True, ensure_ascii=False)
            arg_shingles = _shingles(_word_tokens(canonical_args), 3)

            # Mode 2: Identical / near-identical tool-call loop without workspace state change
            recent_tools = tool_history[-config.tool_window :]
            same_tool_matches = 1
            for _prev_t, prev_name, prev_args, prev_shingles, prev_ws in recent_tools:
                if prev_name != call.tool_name:
                    continue
                # If workspace fingerprint changed between calls, re-running pytest or re-reading
                # after an actual edit is legitimate debugging, not a stuck loop.
                if ws_before and prev_ws and ws_before != prev_ws:
                    continue
                if prev_args == canonical_args or _jaccard(prev_shingles, arg_shingles) >= config.tool_similarity_threshold:
                    same_tool_matches += 1
            tool_history.append((t_idx, call.tool_name, canonical_args, arg_shingles, ws_before))

            if same_tool_matches >= config.min_identical_tool_calls:
                max_tool_repeats = max(max_tool_repeats, same_tool_matches)
                _record_mode(
                    "identical_tool_call",
                    t_idx,
                    f"repeated tool '{call.tool_name}' x{same_tool_matches} without workspace progress",
                )

            # Mode 3: Failing bash / python -c / python3 << retry loop
            if call.tool_name == "bash":
                command = str(call.arguments.get("command", ""))
                if _bash_result_failed(command, result):
                    norm_cmd = _normalize_bash_command(command)
                    cmd_shingles = _shingles(_word_tokens(norm_cmd), 3)
                    err_sig = _extract_error_signature(
                        result.output if result else "",
                        result.exit_code if result else -1,
                    )
                    is_py = _is_python_oneliner_command(command)
                    is_verify = _is_verification_command(command)

                    recent_fails = failing_bash_history[-config.tool_window :]
                    retry_matches = 1
                    py_matches = 1 if is_py else 0
                    for _pt, p_cmd, p_sh, p_err, p_is_py, p_ws in recent_fails:
                        # Legitimate test->edit->retest cycles change workspace fingerprint
                        if is_verify and ws_before and p_ws and ws_before != p_ws:
                            continue
                        cmd_sim = 1.0 if p_cmd == norm_cmd else _jaccard(p_sh, cmd_shingles)
                        same_err_py = is_py and p_is_py and (
                            p_err == err_sig or (ws_before and p_ws and ws_before == p_ws)
                        )
                        if cmd_sim >= config.bash_similarity_threshold or same_err_py:
                            retry_matches += 1
                            if p_is_py:
                                py_matches += 1

                    failing_bash_history.append((t_idx, norm_cmd, cmd_shingles, err_sig, is_py, ws_before))

                    if retry_matches >= config.min_failing_bash_retries:
                        max_bash_retries = max(max_bash_retries, retry_matches)
                        if py_matches >= 2:
                            python_oneliner_loop = True
                        kind = "python -c one-liner" if py_matches >= 2 else "bash command"
                        _record_mode(
                            "failing_bash_retry",
                            t_idx,
                            f"failing {kind} retry x{retry_matches} ({err_sig})",
                        )

    is_looping = bool(detected_modes)
    primary_mode = detected_modes[0] if detected_modes else "clean"
    return AgentLoopObservation(
        is_looping=is_looping,
        primary_mode=primary_mode,
        detected_modes=tuple(detected_modes),
        onset_turn_index=onset_turn,
        evidence=tuple(evidence),
        paragraph_repeat_count=max_para_repeats,
        identical_tool_call_count=max_tool_repeats,
        failing_bash_retry_count=max_bash_retries,
        is_python_oneliner_loop=python_oneliner_loop,
        xml_tool_call_leak_count=xml_leak_count,
        malformed_tool_call_count=malformed_call_count,
    )
