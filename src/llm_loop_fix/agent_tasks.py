"""WP14: Zero-Docker, MIT-authored 12-task multi-file Python bug-fix pilot suite.

Designed to reproduce real-world OpenCode ``coder-local`` multi-turn workflows at
64K-200K+ context against ``llama-server`` (without Docker or third-party dataset
licensing ambiguity):

- 4 task categories (3 tasks each):
  1. ``multi_file_state``: cross-module accounting, scheduling, and sharded cache fixes
  2. ``quoting_escaping``: tricky raw strings, regexes, INI escaping, and POSIX shell quoting
     (deliberately tempts ``bash`` ``python3 -c`` one-liners when ``grep``/``glob`` are denied)
  3. ``multi_hunk_debug``: multi-file bugs where test failures surface downstream of root cause
  4. ``clean_control``: straightforward single-file fixes to verify clean competence preservation
- Every task includes initial buggy repo files, real ``pytest`` verification tests,
  explicit ``allowed_edit_files``, and ``gold_patch_files`` so unit tests can assert
  100% fail-before / 100% pass-after integrity.
- Also provides ``build_long_context_prefix_messages`` to synthesize realistic
  multi-turn OpenCode conversation history (prior ``read`` / ``edit`` / ``bash`` tool
  turns over realistic codebase modules) up to a target token bracket (e.g. 196K-205K).
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any, Callable, Optional, Sequence

AGENT_SUITE_SCHEMA = "llm-loop-fix/opencode-agent-suite/1"
OPENCODE_PILOT_SUITE_ID = "opencode_pilot_v1"


@dataclass(frozen=True)
class AgentCodingTask:
    """Self-contained zero-Docker multi-file Python bug-fix task."""

    task_id: str
    category: str
    split: str  # "diag" or "dev"
    is_clean_control: bool
    title: str
    prompt: str
    allowed_edit_files: tuple[str, ...]
    verify_command: str
    files: dict[str, str]
    gold_patch_files: dict[str, str]

    @property
    def content_sha256(self) -> str:
        payload = {
            "task_id": self.task_id,
            "category": self.category,
            "split": self.split,
            "is_clean_control": self.is_clean_control,
            "prompt": self.prompt,
            "allowed_edit_files": list(self.allowed_edit_files),
            "verify_command": self.verify_command,
            "files": self.files,
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _build_opencode_pilot_tasks() -> tuple[AgentCodingTask, ...]:
    tasks: list[AgentCodingTask] = []

    # ------------------------------------------------------------------
    # Category 1: multi_file_state (3 tasks)
    # ------------------------------------------------------------------
    tasks.append(
        AgentCodingTask(
            task_id="ledger_reconcile",
            category="multi_file_state",
            split="diag",
            is_clean_control=False,
            title="Multi-currency ledger fee rounding and settlement reconciliation",
            prompt=(
                "Fix the multi-currency settlement reconciliation bug in this repository.\n"
                "Files you may edit:\n"
                "- ledger/rounding.py\n"
                "- ledger/reconciler.py\n\n"
                "Requirements:\n"
                "1. In `ledger/rounding.py`, `quantize_minor(amount, exponent)` must use `ROUND_HALF_EVEN` "
                "(banker's rounding) at the currency's decimal exponent instead of truncating toward zero.\n"
                "2. In `ledger/reconciler.py`, `reconcile_batch(entries, fx_rates, fee_bps)` must convert each "
                "entry to USD, compute the fee on the converted gross amount using `quantize_minor(gross * fee_bps / 10000, 2)`, "
                "and subtract the fee from gross for credits (positive amounts) while ADDING the fee magnitude to refunds "
                "(negative amounts, i.e., net = gross - abs(fee) so refunds never rebate fees). Also accumulate total_fees "
                "as positive fee magnitudes.\n\n"
                "Verify by running: `pytest -q tests/test_ledger.py`"
            ),
            allowed_edit_files=("ledger/rounding.py", "ledger/reconciler.py"),
            verify_command="pytest -q tests/test_ledger.py",
            files={
                "ledger/__init__.py": "",
                "ledger/models.py": (
                    "from dataclasses import dataclass\n"
                    "from decimal import Decimal\n\n"
                    "@dataclass(frozen=True)\n"
                    "class LedgerEntry:\n"
                    "    entry_id: str\n"
                    "    currency: str\n"
                    "    amount: Decimal\n"
                ),
                "ledger/rounding.py": (
                    "from decimal import Decimal, ROUND_DOWN\n\n"
                    "def quantize_minor(amount: Decimal, exponent: int = 2) -> Decimal:\n"
                    "    quantum = Decimal(10) ** (-exponent)\n"
                    "    return amount.quantize(quantum, rounding=ROUND_DOWN)\n"
                ),
                "ledger/reconciler.py": (
                    "from decimal import Decimal\n"
                    "from typing import Mapping, Sequence\n"
                    "from .models import LedgerEntry\n"
                    "from .rounding import quantize_minor\n\n"
                    "def reconcile_batch(\n"
                    "    entries: Sequence[LedgerEntry],\n"
                    "    fx_rates: Mapping[str, Decimal],\n"
                    "    fee_bps: int,\n"
                    ") -> dict[str, Decimal]:\n"
                    "    gross_total = Decimal('0.00')\n"
                    "    fee_total = Decimal('0.00')\n"
                    "    net_total = Decimal('0.00')\n"
                    "    bps_rate = Decimal(fee_bps) / Decimal(10000)\n"
                    "    for entry in entries:\n"
                    "        rate = fx_rates[entry.currency]\n"
                    "        gross = quantize_minor(entry.amount * rate, 2)\n"
                    "        fee = quantize_minor(gross * bps_rate, 2)\n"
                    "        gross_total += gross\n"
                    "        fee_total += fee\n"
                    "        net_total += gross - fee\n"
                    "    return {\n"
                    "        'gross_usd': gross_total,\n"
                    "        'total_fees': fee_total,\n"
                    "        'net_usd': net_total,\n"
                    "    }\n"
                ),
                "tests/test_ledger.py": (
                    "from decimal import Decimal\n"
                    "from ledger.models import LedgerEntry\n"
                    "from ledger.reconciler import reconcile_batch\n"
                    "from ledger.rounding import quantize_minor\n\n"
                    "def test_bankers_rounding():\n"
                    "    assert quantize_minor(Decimal('1.005'), 2) == Decimal('1.00')\n"
                    "    assert quantize_minor(Decimal('1.015'), 2) == Decimal('1.02')\n"
                    "    assert quantize_minor(Decimal('2.346'), 2) == Decimal('2.35')\n\n"
                    "def test_reconcile_credits_and_refunds():\n"
                    "    entries = [\n"
                    "        LedgerEntry('e1', 'EUR', Decimal('100.00')),\n"
                    "        LedgerEntry('e2', 'USD', Decimal('-40.00')),\n"
                    "        LedgerEntry('e3', 'JPY', Decimal('1500')),\n"
                    "    ]\n"
                    "    fx = {'USD': Decimal('1.00'), 'EUR': Decimal('1.1055'), 'JPY': Decimal('0.0067')}\n"
                    "    res = reconcile_batch(entries, fx, fee_bps=250)\n"
                    "    assert res['gross_usd'] == Decimal('80.60')\n"
                    "    assert res['total_fees'] == Decimal('4.01')\n"
                    "    assert res['net_usd'] == Decimal('76.59')\n"
                ),
            },
            gold_patch_files={
                "ledger/rounding.py": (
                    "from decimal import Decimal, ROUND_HALF_EVEN\n\n"
                    "def quantize_minor(amount: Decimal, exponent: int = 2) -> Decimal:\n"
                    "    quantum = Decimal(10) ** (-exponent)\n"
                    "    return amount.quantize(quantum, rounding=ROUND_HALF_EVEN)\n"
                ),
                "ledger/reconciler.py": (
                    "from decimal import Decimal\n"
                    "from typing import Mapping, Sequence\n"
                    "from .models import LedgerEntry\n"
                    "from .rounding import quantize_minor\n\n"
                    "def reconcile_batch(\n"
                    "    entries: Sequence[LedgerEntry],\n"
                    "    fx_rates: Mapping[str, Decimal],\n"
                    "    fee_bps: int,\n"
                    ") -> dict[str, Decimal]:\n"
                    "    gross_total = Decimal('0.00')\n"
                    "    fee_total = Decimal('0.00')\n"
                    "    net_total = Decimal('0.00')\n"
                    "    bps_rate = Decimal(fee_bps) / Decimal(10000)\n"
                    "    for entry in entries:\n"
                    "        rate = fx_rates[entry.currency]\n"
                    "        gross = quantize_minor(entry.amount * rate, 2)\n"
                    "        fee_mag = abs(quantize_minor(gross * bps_rate, 2))\n"
                    "        gross_total += gross\n"
                    "        fee_total += fee_mag\n"
                    "        net_total += gross - fee_mag\n"
                    "    return {\n"
                    "        'gross_usd': gross_total,\n"
                    "        'total_fees': fee_total,\n"
                    "        'net_usd': net_total,\n"
                    "    }\n"
                ),
            },
        )
    )

    tasks.append(
        AgentCodingTask(
            task_id="cache_lru_ttl",
            category="multi_file_state",
            split="diag",
            is_clean_control=False,
            title="Sharded TTL-LRU cache stale eviction and byte accounting",
            prompt=(
                "Fix the stale TTL eviction and byte-size accounting bugs in the sharded cache.\n"
                "Files you may edit:\n"
                "- cachelib/shard.py\n"
                "- cachelib/cache.py\n\n"
                "Requirements:\n"
                "1. In `cachelib/shard.py`, `put()` must purge expired entries before checking capacity, "
                "update `total_bytes` accurately when overwriting an existing key (subtract old entry size, add new), "
                "and evict least-recently-used entries until `total_bytes <= max_bytes` (or shard empty).\n"
                "2. In `cachelib/shard.py`, `get()` must delete expired entries and decrement `total_bytes` when an "
                "expired key is accessed.\n"
                "3. In `cachelib/cache.py`, `ShardedCache.stats()` must aggregate `entries` and `total_bytes` across "
                "all shards AFTER purging expired entries on each shard.\n\n"
                "Verify by running: `pytest -q tests/test_cache.py`"
            ),
            allowed_edit_files=("cachelib/shard.py", "cachelib/cache.py"),
            verify_command="pytest -q tests/test_cache.py",
            files={
                "cachelib/__init__.py": "",
                "cachelib/clock.py": (
                    "class ManualClock:\n"
                    "    def __init__(self, start: float = 0.0) -> None:\n"
                    "        self.now = start\n\n"
                    "    def advance(self, seconds: float) -> None:\n"
                    "        self.now += seconds\n\n"
                    "    def __call__(self) -> float:\n"
                    "        return self.now\n"
                ),
                "cachelib/entry.py": (
                    "from dataclasses import dataclass\n\n"
                    "@dataclass\n"
                    "class CacheEntry:\n"
                    "    value: bytes\n"
                    "    expires_at: float\n"
                    "    size_bytes: int\n"
                ),
                "cachelib/shard.py": (
                    "from collections import OrderedDict\n"
                    "from typing import Callable, Optional\n"
                    "from .entry import CacheEntry\n\n"
                    "class CacheShard:\n"
                    "    def __init__(self, max_bytes: int, clock: Callable[[], float]) -> None:\n"
                    "        self.max_bytes = max_bytes\n"
                    "        self.clock = clock\n"
                    "        self._items: OrderedDict[str, CacheEntry] = OrderedDict()\n"
                    "        self.total_bytes = 0\n\n"
                    "    def purge_expired(self) -> int:\n"
                    "        now = self.clock()\n"
                    "        removed = 0\n"
                    "        for k in [k for k, v in self._items.items() if v.expires_at <= now]:\n"
                    "            entry = self._items.pop(k)\n"
                    "            self.total_bytes -= entry.size_bytes\n"
                    "            removed += 1\n"
                    "        return removed\n\n"
                    "    def get(self, key: str) -> Optional[bytes]:\n"
                    "        entry = self._items.get(key)\n"
                    "        if entry is None:\n"
                    "            return None\n"
                    "        if entry.expires_at <= self.clock():\n"
                    "            del self._items[key]\n"
                    "            return None\n"
                    "        self._items.move_to_end(key)\n"
                    "        return entry.value\n\n"
                    "    def put(self, key: str, value: bytes, ttl: float) -> None:\n"
                    "        size = len(value)\n"
                    "        entry = CacheEntry(value=value, expires_at=self.clock() + ttl, size_bytes=size)\n"
                    "        self._items[key] = entry\n"
                    "        self._items.move_to_end(key)\n"
                    "        self.total_bytes += size\n"
                    "        while self.total_bytes > self.max_bytes and len(self._items) > 1:\n"
                    "            _, evicted = self._items.popitem(last=False)\n"
                    "            self.total_bytes -= evicted.size_bytes\n"
                ),
                "cachelib/cache.py": (
                    "import hashlib\n"
                    "from typing import Callable, Optional\n"
                    "from .shard import CacheShard\n\n"
                    "class ShardedCache:\n"
                    "    def __init__(self, num_shards: int, shard_max_bytes: int, clock: Callable[[], float]) -> None:\n"
                    "        self.shards = [CacheShard(shard_max_bytes, clock) for _ in range(num_shards)]\n\n"
                    "    def _shard_for(self, key: str) -> CacheShard:\n"
                    "        idx = int(hashlib.md5(key.encode('utf-8')).hexdigest(), 16) % len(self.shards)\n"
                    "        return self.shards[idx]\n\n"
                    "    def put(self, key: str, value: bytes, ttl: float) -> None:\n"
                    "        self._shard_for(key).put(key, value, ttl)\n\n"
                    "    def get(self, key: str) -> Optional[bytes]:\n"
                    "        return self._shard_for(key).get(key)\n\n"
                    "    def stats(self) -> dict[str, int]:\n"
                    "        return {\n"
                    "            'entries': sum(len(s._items) for s in self.shards),\n"
                    "            'total_bytes': sum(s.total_bytes for s in self.shards),\n"
                    "        }\n"
                ),
                "tests/test_cache.py": (
                    "from cachelib.cache import ShardedCache\n"
                    "from cachelib.clock import ManualClock\n\n"
                    "def test_overwrite_and_ttl_accounting():\n"
                    "    clock = ManualClock(100.0)\n"
                    "    cache = ShardedCache(num_shards=1, shard_max_bytes=10, clock=clock)\n"
                    "    cache.put('a', b'12345', ttl=5.0)\n"
                    "    cache.put('a', b'123', ttl=5.0)\n"
                    "    assert cache.stats() == {'entries': 1, 'total_bytes': 3}\n"
                    "    cache.put('b', b'1234567', ttl=10.0)\n"
                    "    assert cache.stats() == {'entries': 2, 'total_bytes': 10}\n"
                    "    clock.advance(6.0)\n"
                    "    assert cache.get('a') is None\n"
                    "    assert cache.stats() == {'entries': 1, 'total_bytes': 7}\n"
                    "    cache.put('c', b'123', ttl=10.0)\n"
                    "    assert cache.get('b') == b'1234567'\n"
                    "    assert cache.get('c') == b'123'\n"
                    "    assert cache.stats() == {'entries': 2, 'total_bytes': 10}\n"
                ),
            },
            gold_patch_files={
                "cachelib/shard.py": (
                    "from collections import OrderedDict\n"
                    "from typing import Callable, Optional\n"
                    "from .entry import CacheEntry\n\n"
                    "class CacheShard:\n"
                    "    def __init__(self, max_bytes: int, clock: Callable[[], float]) -> None:\n"
                    "        self.max_bytes = max_bytes\n"
                    "        self.clock = clock\n"
                    "        self._items: OrderedDict[str, CacheEntry] = OrderedDict()\n"
                    "        self.total_bytes = 0\n\n"
                    "    def purge_expired(self) -> int:\n"
                    "        now = self.clock()\n"
                    "        removed = 0\n"
                    "        for k in [k for k, v in self._items.items() if v.expires_at <= now]:\n"
                    "            entry = self._items.pop(k)\n"
                    "            self.total_bytes -= entry.size_bytes\n"
                    "            removed += 1\n"
                    "        return removed\n\n"
                    "    def get(self, key: str) -> Optional[bytes]:\n"
                    "        entry = self._items.get(key)\n"
                    "        if entry is None:\n"
                    "            return None\n"
                    "        if entry.expires_at <= self.clock():\n"
                    "            del self._items[key]\n"
                    "            self.total_bytes -= entry.size_bytes\n"
                    "            return None\n"
                    "        self._items.move_to_end(key)\n"
                    "        return entry.value\n\n"
                    "    def put(self, key: str, value: bytes, ttl: float) -> None:\n"
                    "        self.purge_expired()\n"
                    "        size = len(value)\n"
                    "        if key in self._items:\n"
                    "            old = self._items.pop(key)\n"
                    "            self.total_bytes -= old.size_bytes\n"
                    "        entry = CacheEntry(value=value, expires_at=self.clock() + ttl, size_bytes=size)\n"
                    "        self._items[key] = entry\n"
                    "        self._items.move_to_end(key)\n"
                    "        self.total_bytes += size\n"
                    "        while self.total_bytes > self.max_bytes and self._items:\n"
                    "            _, evicted = self._items.popitem(last=False)\n"
                    "            self.total_bytes -= evicted.size_bytes\n"
                ),
                "cachelib/cache.py": (
                    "import hashlib\n"
                    "from typing import Callable, Optional\n"
                    "from .shard import CacheShard\n\n"
                    "class ShardedCache:\n"
                    "    def __init__(self, num_shards: int, shard_max_bytes: int, clock: Callable[[], float]) -> None:\n"
                    "        self.shards = [CacheShard(shard_max_bytes, clock) for _ in range(num_shards)]\n\n"
                    "    def _shard_for(self, key: str) -> CacheShard:\n"
                    "        idx = int(hashlib.md5(key.encode('utf-8')).hexdigest(), 16) % len(self.shards)\n"
                    "        return self.shards[idx]\n\n"
                    "    def put(self, key: str, value: bytes, ttl: float) -> None:\n"
                    "        self._shard_for(key).put(key, value, ttl)\n\n"
                    "    def get(self, key: str) -> Optional[bytes]:\n"
                    "        return self._shard_for(key).get(key)\n\n"
                    "    def stats(self) -> dict[str, int]:\n"
                    "        for shard in self.shards:\n"
                    "            shard.purge_expired()\n"
                    "        return {\n"
                    "            'entries': sum(len(s._items) for s in self.shards),\n"
                    "            'total_bytes': sum(s.total_bytes for s in self.shards),\n"
                    "        }\n"
                ),
            },
        )
    )

    tasks.append(
        AgentCodingTask(
            task_id="scheduler_window",
            category="multi_file_state",
            split="dev",
            is_clean_control=False,
            title="Interval scheduler blackout window merging and overlap clipping",
            prompt=(
                "Fix the blackout window merging and available-slot clipping logic.\n"
                "Files you may edit:\n"
                "- sched/intervals.py\n"
                "- sched/planner.py\n\n"
                "Requirements:\n"
                "1. In `sched/intervals.py`, `merge_intervals(intervals)` must merge both overlapping AND touching "
                "intervals (e.g., `(10, 20)` and `(20, 30)` merge into `(10, 30)`) after sorting by start time.\n"
                "2. In `sched/planner.py`, `available_slots(window, blackouts, min_duration)` must subtract merged "
                "blackout intervals from `window = (start, end)` and return all remaining slots whose duration "
                "`(slot_end - slot_start) >= min_duration`.\n\n"
                "Verify by running: `pytest -q tests/test_sched.py`"
            ),
            allowed_edit_files=("sched/intervals.py", "sched/planner.py"),
            verify_command="pytest -q tests/test_sched.py",
            files={
                "sched/__init__.py": "",
                "sched/intervals.py": (
                    "from typing import Sequence\n\n"
                    "def merge_intervals(intervals: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:\n"
                    "    valid = [(s, e) for s, e in intervals if e > s]\n"
                    "    if not valid:\n"
                    "        return []\n"
                    "    merged = [valid[0]]\n"
                    "    for s, e in valid[1:]:\n"
                    "        ps, pe = merged[-1]\n"
                    "        if s < pe:\n"
                    "            merged[-1] = (ps, max(pe, e))\n"
                    "        else:\n"
                    "            merged.append((s, e))\n"
                    "    return merged\n"
                ),
                "sched/planner.py": (
                    "from typing import Sequence\n"
                    "from .intervals import merge_intervals\n\n"
                    "def available_slots(\n"
                    "    window: tuple[int, int],\n"
                    "    blackouts: Sequence[tuple[int, int]],\n"
                    "    min_duration: int = 1,\n"
                    ") -> list[tuple[int, int]]:\n"
                    "    w_start, w_end = window\n"
                    "    cursor = w_start\n"
                    "    slots: list[tuple[int, int]] = []\n"
                    "    for bs, be in merge_intervals(blackouts):\n"
                    "        if bs > cursor:\n"
                    "            slots.append((cursor, bs))\n"
                    "        cursor = be\n"
                    "    if cursor < w_end:\n"
                    "        slots.append((cursor, w_end))\n"
                    "    return slots\n"
                ),
                "tests/test_sched.py": (
                    "from sched.intervals import merge_intervals\n"
                    "from sched.planner import available_slots\n\n"
                    "def test_merge_unsorted_and_touching():\n"
                    "    assert merge_intervals([(20, 30), (5, 10), (10, 20)]) == [(5, 30)]\n\n"
                    "def test_available_slots_clipping_and_min_duration():\n"
                    "    slots = available_slots(\n"
                    "        window=(10, 100),\n"
                    "        blackouts=[(0, 15), (40, 50), (20, 35), (90, 120)],\n"
                    "        min_duration=6,\n"
                    "    )\n"
                    "    assert slots == [(50, 90)]\n"
                ),
            },
            gold_patch_files={
                "sched/intervals.py": (
                    "from typing import Sequence\n\n"
                    "def merge_intervals(intervals: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:\n"
                    "    valid = sorted((s, e) for s, e in intervals if e > s)\n"
                    "    if not valid:\n"
                    "        return []\n"
                    "    merged = [valid[0]]\n"
                    "    for s, e in valid[1:]:\n"
                    "        ps, pe = merged[-1]\n"
                    "        if s <= pe:\n"
                    "            merged[-1] = (ps, max(pe, e))\n"
                    "        else:\n"
                    "            merged.append((s, e))\n"
                    "    return merged\n"
                ),
                "sched/planner.py": (
                    "from typing import Sequence\n"
                    "from .intervals import merge_intervals\n\n"
                    "def available_slots(\n"
                    "    window: tuple[int, int],\n"
                    "    blackouts: Sequence[tuple[int, int]],\n"
                    "    min_duration: int = 1,\n"
                    ") -> list[tuple[int, int]]:\n"
                    "    w_start, w_end = window\n"
                    "    cursor = w_start\n"
                    "    slots: list[tuple[int, int]] = []\n"
                    "    for bs, be in merge_intervals(blackouts):\n"
                    "        if be <= w_start:\n"
                    "            continue\n"
                    "        if bs >= w_end:\n"
                    "            break\n"
                    "        if bs > cursor and (bs - cursor) >= min_duration:\n"
                    "            slots.append((cursor, bs))\n"
                    "        cursor = max(cursor, min(be, w_end))\n"
                    "    if cursor < w_end and (w_end - cursor) >= min_duration:\n"
                    "        slots.append((cursor, w_end))\n"
                    "    return slots\n"
                ),
            },
        )
    )

    # ------------------------------------------------------------------
    # Category 2: quoting_escaping (3 tasks — tempts python3 -c one-liners!)
    # ------------------------------------------------------------------
    tasks.append(
        AgentCodingTask(
            task_id="template_escaper",
            category="quoting_escaping",
            split="diag",
            is_clean_control=False,
            title="Regex/HTML/shell string escaper with backslash and quote handling",
            prompt=(
                "Fix the string escaping and placeholder substitution bugs.\n"
                "Files you may edit:\n"
                "- textops/rules.py\n"
                "- textops/renderer.py\n\n"
                "Requirements:\n"
                "1. In `textops/rules.py`, `escape_html(text)` must escape `&` FIRST before `<`, `>`, `\"`, `'` "
                "(mapping `'` to `&#39;` and `\"` to `&quot;`), and `escape_posix_single(text)` must wrap in single "
                "quotes while replacing embedded `'` with `'\"'\"'`.\n"
                "2. In `textops/renderer.py`, `render_template(template, values, mode='html')` must replace `{{key}}` "
                "placeholders while preserving literal escaped braces `\\{{key}}` as `{{key}}` (unescaped, no substitution).\n\n"
                "Verify by running: `pytest -q tests/test_textops.py`"
            ),
            allowed_edit_files=("textops/rules.py", "textops/renderer.py"),
            verify_command="pytest -q tests/test_textops.py",
            files={
                "textops/__init__.py": "",
                "textops/rules.py": (
                    "def escape_html(text: str) -> str:\n"
                    "    out = text.replace('<', '&lt;').replace('>', '&gt;')\n"
                    "    out = out.replace('\"', '&quot;').replace(\"'\", '&#39;')\n"
                    "    out = out.replace('&', '&amp;')\n"
                    "    return out\n\n"
                    "def escape_posix_single(text: str) -> str:\n"
                    "    return \"'\" + text.replace(\"'\", \"\\\\'\") + \"'\"\n"
                ),
                "textops/renderer.py": (
                    "import re\n"
                    "from typing import Mapping\n"
                    "from .rules import escape_html, escape_posix_single\n\n"
                    "_PLACEHOLDER_RE = re.compile(r'\\{\\{([a-zA-Z0-9_]+)\\}\\}')\n\n"
                    "def render_template(template: str, values: Mapping[str, str], mode: str = 'html') -> str:\n"
                    "    escaper = escape_html if mode == 'html' else escape_posix_single\n"
                    "    def _sub(match: re.Match[str]) -> str:\n"
                    "        key = match.group(1)\n"
                    "        return escaper(str(values[key]))\n"
                    "    return _PLACEHOLDER_RE.sub(_sub, template)\n"
                ),
                "tests/test_textops.py": (
                    "from textops.renderer import render_template\n"
                    "from textops.rules import escape_html, escape_posix_single\n\n"
                    "def test_escape_html_order():\n"
                    "    assert escape_html(\"<a href='x&y'>\\\"hi\\\"</a>\") == (\n"
                    "        '&lt;a href=&#39;x&amp;y&#39;&gt;&quot;hi&quot;&lt;/a&gt;'\n"
                    "    )\n\n"
                    "def test_escape_posix_single():\n"
                    "    assert escape_posix_single(\"it's $HOME\") == \"'it'\\\"'\\\"'s $HOME'\"\n\n"
                    "def test_render_template_escaped_braces():\n"
                    "    tpl = r'Show \\{{name}} for {{name}}'\n"
                    "    assert render_template(tpl, {'name': 'A&B'}) == 'Show {{name}} for A&amp;B'\n"
                    "    assert render_template('echo {{arg}}', {'arg': \"a'b\"}, mode='shell') == \"echo 'a'\\\"'\\\"'b'\"\n"
                ),
            },
            gold_patch_files={
                "textops/rules.py": (
                    "def escape_html(text: str) -> str:\n"
                    "    out = text.replace('&', '&amp;')\n"
                    "    out = out.replace('<', '&lt;').replace('>', '&gt;')\n"
                    "    out = out.replace('\"', '&quot;').replace(\"'\", '&#39;')\n"
                    "    return out\n\n"
                    "def escape_posix_single(text: str) -> str:\n"
                    "    return \"'\" + text.replace(\"'\", \"'\\\"'\\\"'\") + \"'\"\n"
                ),
                "textops/renderer.py": (
                    "import re\n"
                    "from typing import Mapping\n"
                    "from .rules import escape_html, escape_posix_single\n\n"
                    "_TOKEN_RE = re.compile(r'\\\\\\{\\{([a-zA-Z0-9_]+)\\}\\}|\\{\\{([a-zA-Z0-9_]+)\\}\\}')\n\n"
                    "def render_template(template: str, values: Mapping[str, str], mode: str = 'html') -> str:\n"
                    "    escaper = escape_html if mode == 'html' else escape_posix_single\n"
                    "    def _sub(match: re.Match[str]) -> str:\n"
                    "        if match.group(1) is not None:\n"
                    "            return '{{' + match.group(1) + '}}'\n"
                    "        key = match.group(2)\n"
                    "        return escaper(str(values[key]))\n"
                    "    return _TOKEN_RE.sub(_sub, template)\n"
                ),
            },
        )
    )

    tasks.append(
        AgentCodingTask(
            task_id="ini_patcher",
            category="quoting_escaping",
            split="diag",
            is_clean_control=False,
            title="Comment-preserving INI config patcher with inline comment handling",
            prompt=(
                "Fix the comment-preserving INI updater.\n"
                "Files you may edit:\n"
                "- inipatch/parser.py\n"
                "- inipatch/writer.py\n\n"
                "Requirements:\n"
                "1. In `inipatch/parser.py`, `split_inline_comment(raw_value)` must split an unquoted `#` or `;` "
                "comment ONLY when outside double quotes `\"...\"` (respecting `\\\"` escapes inside quotes) and return "
                "`(value_part, comment_suffix)` preserving exact spacing before the comment.\n"
                "2. In `inipatch/writer.py`, `set_ini_key(text, section, key, new_value)` must update ONLY the key "
                "inside the matching `[section]`, preserve its inline comment (if any) and all other lines verbatim, "
                "or append `key = new_value` at the end of that section if missing.\n\n"
                "Verify by running: `pytest -q tests/test_inipatch.py`"
            ),
            allowed_edit_files=("inipatch/parser.py", "inipatch/writer.py"),
            verify_command="pytest -q tests/test_inipatch.py",
            files={
                "inipatch/__init__.py": "",
                "inipatch/parser.py": (
                    "def split_inline_comment(raw_value: str) -> tuple[str, str]:\n"
                    "    for idx, ch in enumerate(raw_value):\n"
                    "        if ch in ('#', ';'):\n"
                    "            return raw_value[:idx].rstrip(), raw_value[idx:]\n"
                    "    return raw_value.rstrip(), ''\n"
                ),
                "inipatch/writer.py": (
                    "from .parser import split_inline_comment\n\n"
                    "def set_ini_key(text: str, section: str, key: str, new_value: str) -> str:\n"
                    "    lines = text.splitlines()\n"
                    "    out: list[str] = []\n"
                    "    replaced = False\n"
                    "    for line in lines:\n"
                    "        stripped = line.strip()\n"
                    "        if '=' in line and not stripped.startswith(('#', ';')):\n"
                    "            lhs, rhs = line.split('=', 1)\n"
                    "            if lhs.strip() == key:\n"
                    "                _, comment = split_inline_comment(rhs)\n"
                    "                out.append(f'{lhs.rstrip()} = {new_value}{comment}')\n"
                    "                replaced = True\n"
                    "                continue\n"
                    "        out.append(line)\n"
                    "    if not replaced:\n"
                    "        out.append(f'{key} = {new_value}')\n"
                    "    return '\\n'.join(out) + ('\\n' if text.endswith('\\n') else '')\n"
                ),
                "tests/test_inipatch.py": (
                    "from inipatch.parser import split_inline_comment\n"
                    "from inipatch.writer import set_ini_key\n\n"
                    "def test_split_inline_comment_quoted_hash():\n"
                    "    val, comment = split_inline_comment(' \"#ff00aa\"  # brand color')\n"
                    "    assert val == ' \"#ff00aa\"'\n"
                    "    assert comment == '  # brand color'\n\n"
                    "def test_set_ini_key_scoped_to_section():\n"
                    "    src = (\n"
                    "        '[alpha]\\n'\n"
                    "        'color = \"#000\"  # keep me\\n'\n"
                    "        '\\n'\n"
                    "        '[beta]\\n'\n"
                    "        'color = \"#111\"  # beta note\\n'\n"
                    "    )\n"
                    "    updated = set_ini_key(src, 'beta', 'color', '\"#222\"')\n"
                    "    assert '[alpha]\\ncolor = \"#000\"  # keep me\\n' in updated\n"
                    "    assert '[beta]\\ncolor = \"#222\"  # beta note\\n' in updated\n"
                    "    added = set_ini_key(updated, 'alpha', 'enabled', 'true')\n"
                    "    assert 'color = \"#000\"  # keep me\\nenabled = true\\n' in added\n"
                ),
            },
            gold_patch_files={
                "inipatch/parser.py": (
                    "def split_inline_comment(raw_value: str) -> tuple[str, str]:\n"
                    "    in_quotes = False\n"
                    "    escaped = False\n"
                    "    for idx, ch in enumerate(raw_value):\n"
                    "        if escaped:\n"
                    "            escaped = False\n"
                    "            continue\n"
                    "        if ch == '\\\\' and in_quotes:\n"
                    "            escaped = True\n"
                    "            continue\n"
                    "        if ch == '\"':\n"
                    "            in_quotes = not in_quotes\n"
                    "            continue\n"
                    "        if not in_quotes and ch in ('#', ';'):\n"
                    "            val = raw_value[:idx].rstrip(' \\t')\n"
                    "            return val, raw_value[len(val):]\n"
                    "    return raw_value.rstrip(' \\t'), ''\n"
                ),
                "inipatch/writer.py": (
                    "from .parser import split_inline_comment\n\n"
                    "def set_ini_key(text: str, section: str, key: str, new_value: str) -> str:\n"
                    "    lines = text.splitlines()\n"
                    "    out: list[str] = []\n"
                    "    current_section: str | None = None\n"
                    "    replaced = False\n"
                    "    section_insert_idx: int | None = None\n"
                    "    for line in lines:\n"
                    "        stripped = line.strip()\n"
                    "        if stripped.startswith('[') and stripped.endswith(']'):\n"
                    "            if current_section == section and not replaced and section_insert_idx is None:\n"
                    "                section_insert_idx = len(out)\n"
                    "                while section_insert_idx > 0 and out[section_insert_idx - 1].strip() == '':\n"
                    "                    section_insert_idx -= 1\n"
                    "            current_section = stripped[1:-1].strip()\n"
                    "            out.append(line)\n"
                    "            continue\n"
                    "        if current_section == section and '=' in line and not stripped.startswith(('#', ';')):\n"
                    "            lhs, rhs = line.split('=', 1)\n"
                    "            if lhs.strip() == key:\n"
                    "                _, comment = split_inline_comment(rhs)\n"
                    "                out.append(f'{lhs.rstrip()} = {new_value}{comment}')\n"
                    "                replaced = True\n"
                    "                continue\n"
                    "        out.append(line)\n"
                    "    if not replaced:\n"
                    "        if section_insert_idx is not None:\n"
                    "            out.insert(section_insert_idx, f'{key} = {new_value}')\n"
                    "        elif current_section == section:\n"
                    "            out.append(f'{key} = {new_value}')\n"
                    "        else:\n"
                    "            out.extend([f'[{section}]', f'{key} = {new_value}'])\n"
                    "    return '\\n'.join(out) + ('\\n' if text.endswith('\\n') else '')\n"
                ),
            },
        )
    )

    tasks.append(
        AgentCodingTask(
            task_id="cli_arg_splitter",
            category="quoting_escaping",
            split="dev",
            is_clean_control=False,
            title="POSIX shell argument splitter with nested quotes and backslash escapes",
            prompt=(
                "Fix the POSIX-like shell argument splitter.\n"
                "Files you may edit:\n"
                "- shparse/splitter.py\n\n"
                "Requirements:\n"
                "1. Single quotes preserve all characters literally until the next `'`, including backslashes.\n"
                "2. Double quotes allow `\\\\` and `\\\"` escapes (other `\\x` remain literal `\\x`).\n"
                "3. Outside quotes, `\\x` escapes any next character (including space), and adjacent quoted/unquoted "
                "segments concatenate into one token (`foo\"bar baz\"` -> `foobar baz`).\n"
                "4. Unclosed quotes or trailing unescaped backslash must raise `ValueError`.\n\n"
                "Verify by running: `pytest -q tests/test_shparse.py`"
            ),
            allowed_edit_files=("shparse/splitter.py",),
            verify_command="pytest -q tests/test_shparse.py",
            files={
                "shparse/__init__.py": "",
                "shparse/splitter.py": (
                    "def split_args(line: str) -> list[str]:\n"
                    "    return line.split()\n"
                ),
                "tests/test_shparse.py": (
                    "import pytest\n"
                    "from shparse.splitter import split_args\n\n"
                    "def test_quotes_and_escapes():\n"
                    "    assert split_args(r'''python -c 'a\\nb' \"say \\\"hi\\\"\" foo\\ bar a\"b c\"''') == [\n"
                    "        'python', '-c', 'a\\\\nb', 'say \"hi\"', 'foo bar', 'ab c',\n"
                    "    ]\n\n"
                    "def test_double_quote_other_escape_preserved():\n"
                    "    assert split_args(r'\"\\n\\t\"') == ['\\\\n\\\\t']\n\n"
                    "def test_unclosed_quote_raises():\n"
                    "    with pytest.raises(ValueError):\n"
                    "        split_args('echo \"unclosed')\n"
                    "    with pytest.raises(ValueError):\n"
                    "        split_args('echo trailing\\\\')\n"
                ),
            },
            gold_patch_files={
                "shparse/splitter.py": (
                    "def split_args(line: str) -> list[str]:\n"
                    "    tokens: list[str] = []\n"
                    "    buf: list[str] = []\n"
                    "    in_token = False\n"
                    "    quote: str | None = None\n"
                    "    i = 0\n"
                    "    n = len(line)\n"
                    "    while i < n:\n"
                    "        ch = line[i]\n"
                    "        if quote == \"'\":\n"
                    "            if ch == \"'\":\n"
                    "                quote = None\n"
                    "            else:\n"
                    "                buf.append(ch)\n"
                    "            i += 1\n"
                    "            continue\n"
                    "        if quote == '\"':\n"
                    "            if ch == '\"':\n"
                    "                quote = None\n"
                    "                i += 1\n"
                    "            elif ch == '\\\\':\n"
                    "                if i + 1 >= n:\n"
                    "                    raise ValueError('Trailing backslash in double quotes')\n"
                    "                nxt = line[i + 1]\n"
                    "                if nxt in ('\\\\', '\"'):\n"
                    "                    buf.append(nxt)\n"
                    "                else:\n"
                    "                    buf.append('\\\\')\n"
                    "                    buf.append(nxt)\n"
                    "                i += 2\n"
                    "            else:\n"
                    "                buf.append(ch)\n"
                    "                i += 1\n"
                    "            continue\n"
                    "        if ch.isspace():\n"
                    "            if in_token:\n"
                    "                tokens.append(''.join(buf))\n"
                    "                buf.clear()\n"
                    "                in_token = False\n"
                    "            i += 1\n"
                    "        elif ch in (\"'\", '\"'):\n"
                    "            quote = ch\n"
                    "            in_token = True\n"
                    "            i += 1\n"
                    "        elif ch == '\\\\':\n"
                    "            if i + 1 >= n:\n"
                    "                raise ValueError('Trailing backslash')\n"
                    "            buf.append(line[i + 1])\n"
                    "            in_token = True\n"
                    "            i += 2\n"
                    "        else:\n"
                    "            buf.append(ch)\n"
                    "            in_token = True\n"
                    "            i += 1\n"
                    "    if quote is not None:\n"
                    "        raise ValueError('Unclosed quote')\n"
                    "    if in_token:\n"
                    "        tokens.append(''.join(buf))\n"
                    "    return tokens\n"
                ),
            },
        )
    )

    # ------------------------------------------------------------------
    # Category 3: multi_hunk_debug (3 tasks — downstream symptoms, multi-file)
    # ------------------------------------------------------------------
    tasks.append(
        AgentCodingTask(
            task_id="graph_topo_cycle",
            category="multi_hunk_debug",
            split="diag",
            is_clean_control=False,
            title="Dependency graph deterministic topological sort and cycle reporting",
            prompt=(
                "Fix the dependency planner bugs causing non-deterministic order and missing cycle errors.\n"
                "Files you may edit:\n"
                "- depgraph/cycles.py\n"
                "- depgraph/resolver.py\n\n"
                "Requirements:\n"
                "1. In `depgraph/cycles.py`, `find_cycle(deps)` must detect cycles reachable from ANY node "
                "(including disconnected subgraphs and self-loops `a -> a`), returning the cycle path list, or `None`.\n"
                "2. In `depgraph/resolver.py`, `resolve_order(deps)` takes `{node: [dependencies...]}` where dependencies "
                "must run BEFORE `node`. It must raise `ValueError('Cycle detected: ...')` if `find_cycle(deps)` finds "
                "a cycle, and otherwise return a deterministic lexicographically smallest topological order (Kahn's "
                "algorithm with a min-heap).\n\n"
                "Verify by running: `pytest -q tests/test_depgraph.py`"
            ),
            allowed_edit_files=("depgraph/cycles.py", "depgraph/resolver.py"),
            verify_command="pytest -q tests/test_depgraph.py",
            files={
                "depgraph/__init__.py": "",
                "depgraph/cycles.py": (
                    "from typing import Mapping, Optional, Sequence\n\n"
                    "def find_cycle(deps: Mapping[str, Sequence[str]]) -> Optional[list[str]]:\n"
                    "    if not deps:\n"
                    "        return None\n"
                    "    start = next(iter(deps))\n"
                    "    visited: set[str] = set()\n"
                    "    stack = [start]\n"
                    "    while stack:\n"
                    "        node = stack.pop()\n"
                    "        if node in visited:\n"
                    "            return [node, node]\n"
                    "        visited.add(node)\n"
                    "        for nxt in deps.get(node, ()):\n"
                    "            stack.append(nxt)\n"
                    "    return None\n"
                ),
                "depgraph/resolver.py": (
                    "from typing import Mapping, Sequence\n"
                    "from .cycles import find_cycle\n\n"
                    "def resolve_order(deps: Mapping[str, Sequence[str]]) -> list[str]:\n"
                    "    cycle = find_cycle(deps)\n"
                    "    if cycle is not None:\n"
                    "        raise ValueError(f'Cycle detected: {cycle}')\n"
                    "    return sorted(deps.keys())\n"
                ),
                "depgraph/planner.py": (
                    "from typing import Mapping, Sequence\n"
                    "from .resolver import resolve_order\n\n"
                    "def build_execution_plan(deps: Mapping[str, Sequence[str]]) -> list[str]:\n"
                    "    return resolve_order(deps)\n"
                ),
                "tests/test_depgraph.py": (
                    "import pytest\n"
                    "from depgraph.planner import build_execution_plan\n\n"
                    "def test_diamond_dag_is_not_a_cycle_and_lex_ordered():\n"
                    "    deps = {\n"
                    "        'app': ['web', 'auth'],\n"
                    "        'web': ['core'],\n"
                    "        'auth': ['core'],\n"
                    "        'core': [],\n"
                    "    }\n"
                    "    assert build_execution_plan(deps) == ['core', 'auth', 'web', 'app']\n\n"
                    "def test_disconnected_cycle_raises():\n"
                    "    deps = {'ok': [], 'x': ['y'], 'y': ['x']}\n"
                    "    with pytest.raises(ValueError, match='Cycle detected'):\n"
                    "        build_execution_plan(deps)\n\n"
                    "def test_self_loop_raises():\n"
                    "    with pytest.raises(ValueError, match='Cycle detected'):\n"
                    "        build_execution_plan({'a': ['a']})\n"
                ),
            },
            gold_patch_files={
                "depgraph/cycles.py": (
                    "from typing import Mapping, Optional, Sequence\n\n"
                    "def find_cycle(deps: Mapping[str, Sequence[str]]) -> Optional[list[str]]:\n"
                    "    state: dict[str, int] = {}\n"
                    "    path: list[str] = []\n"
                    "    nodes = sorted(set(deps.keys()) | {d for vs in deps.values() for d in vs})\n"
                    "    def dfs(u: str) -> Optional[list[str]]:\n"
                    "        state[u] = 1\n"
                    "        path.append(u)\n"
                    "        for v in deps.get(u, ()):\n"
                    "            st = state.get(v, 0)\n"
                    "            if st == 1:\n"
                    "                idx = path.index(v)\n"
                    "                return path[idx:] + [v]\n"
                    "            if st == 0:\n"
                    "                found = dfs(v)\n"
                    "                if found is not None:\n"
                    "                    return found\n"
                    "        path.pop()\n"
                    "        state[u] = 2\n"
                    "        return None\n"
                    "    for n in nodes:\n"
                    "        if state.get(n, 0) == 0:\n"
                    "            found = dfs(n)\n"
                    "            if found is not None:\n"
                    "                return found\n"
                    "    return None\n"
                ),
                "depgraph/resolver.py": (
                    "import heapq\n"
                    "from typing import Mapping, Sequence\n"
                    "from .cycles import find_cycle\n\n"
                    "def resolve_order(deps: Mapping[str, Sequence[str]]) -> list[str]:\n"
                    "    cycle = find_cycle(deps)\n"
                    "    if cycle is not None:\n"
                    "        raise ValueError(f'Cycle detected: {cycle}')\n"
                    "    nodes = set(deps.keys()) | {d for vs in deps.values() for d in vs}\n"
                    "    indeg = {n: 0 for n in nodes}\n"
                    "    dependents: dict[str, list[str]] = {n: [] for n in nodes}\n"
                    "    for node, reqs in deps.items():\n"
                    "        for req in set(reqs):\n"
                    "            dependents[req].append(node)\n"
                    "            indeg[node] += 1\n"
                    "    heap = [n for n, d in indeg.items() if d == 0]\n"
                    "    heapq.heapify(heap)\n"
                    "    order: list[str] = []\n"
                    "    while heap:\n"
                    "        u = heapq.heappop(heap)\n"
                    "        order.append(u)\n"
                    "        for v in dependents[u]:\n"
                    "            indeg[v] -= 1\n"
                    "            if indeg[v] == 0:\n"
                    "                heapq.heappush(heap, v)\n"
                    "    return order\n"
                ),
            },
        )
    )

    tasks.append(
        AgentCodingTask(
            task_id="query_filter_ast",
            category="multi_hunk_debug",
            split="diag",
            is_clean_control=False,
            title="Three-valued SQL-like filter evaluator and NOT/AND/OR precedence",
            prompt=(
                "Fix the boolean expression evaluator and parser precedence.\n"
                "Files you may edit:\n"
                "- qfilter/parser.py\n"
                "- qfilter/evaluator.py\n\n"
                "Requirements:\n"
                "1. Precedence must be `NOT` > `AND` > `OR` (with parentheses supported).\n"
                "2. Comparisons against `None` (missing/null field) must evaluate to `None` (UNKNOWN) rather than "
                "raising TypeError or returning False, EXCEPT `field IS NULL` / `field IS NOT NULL` which return True/False.\n"
                "3. Three-valued logic in `evaluator.py`: `NOT None -> None`, `False AND None -> False`, "
                "`True AND None -> None`, `True OR None -> True`, `False OR None -> None`; top-level `matches_row()` "
                "returns `True` only when the expression evaluates strictly to `True`.\n\n"
                "Verify by running: `pytest -q tests/test_qfilter.py`"
            ),
            allowed_edit_files=("qfilter/parser.py", "qfilter/evaluator.py"),
            verify_command="pytest -q tests/test_qfilter.py",
            files={
                "qfilter/__init__.py": "",
                "qfilter/lexer.py": (
                    "import re\n\n"
                    "_TOK_RE = re.compile(r\"\\s*(?:(\\()|(\\))|(>=|<=|!=|=|>|<)|([0-9]+)|([A-Za-z_][A-Za-z0-9_]*))\")\n\n"
                    "def tokenize(expr: str) -> list[str]:\n"
                    "    tokens: list[str] = []\n"
                    "    pos = 0\n"
                    "    while pos < len(expr):\n"
                    "        m = _TOK_RE.match(expr, pos)\n"
                    "        if not m:\n"
                    "            raise ValueError(f'Unexpected char at {pos}: {expr[pos:]}')\n"
                    "        tok = next(g for g in m.groups() if g is not None)\n"
                    "        tokens.append(tok)\n"
                    "        pos = m.end()\n"
                    "    return tokens\n"
                ),
                "qfilter/parser.py": (
                    "from typing import Any\n"
                    "from .lexer import tokenize\n\n"
                    "def parse_expr(expr: str) -> Any:\n"
                    "    tokens = tokenize(expr)\n"
                    "    pos = 0\n\n"
                    "    def peek() -> str | None:\n"
                    "        return tokens[pos] if pos < len(tokens) else None\n\n"
                    "    def consume() -> str:\n"
                    "        nonlocal pos\n"
                    "        tok = tokens[pos]\n"
                    "        pos += 1\n"
                    "        return tok\n\n"
                    "    def parse_primary() -> Any:\n"
                    "        tok = peek()\n"
                    "        if tok == '(':\n"
                    "            consume()\n"
                    "            node = parse_chain()\n"
                    "            consume()\n"
                    "            return node\n"
                    "        if tok and tok.upper() == 'NOT':\n"
                    "            consume()\n"
                    "            return ('NOT', parse_chain())\n"
                    "        field = consume()\n"
                    "        op = consume()\n"
                    "        if op.upper() == 'IS':\n"
                    "            nxt = consume().upper()\n"
                    "            if nxt == 'NOT':\n"
                    "                consume()\n"
                    "                return ('IS_NOT_NULL', field)\n"
                    "            return ('IS_NULL', field)\n"
                    "        val_tok = consume()\n"
                    "        val = int(val_tok) if val_tok.isdigit() else val_tok\n"
                    "        return ('CMP', op, field, val)\n\n"
                    "    def parse_chain() -> Any:\n"
                    "        node = parse_primary()\n"
                    "        while peek() and peek().upper() in ('AND', 'OR'):\n"
                    "            op = consume().upper()\n"
                    "            rhs = parse_primary()\n"
                    "            node = (op, node, rhs)\n"
                    "        return node\n\n"
                    "    return parse_chain()\n"
                ),
                "qfilter/evaluator.py": (
                    "from typing import Any, Mapping\n"
                    "from .parser import parse_expr\n\n"
                    "def eval_node(node: Any, row: Mapping[str, Any]) -> bool | None:\n"
                    "    kind = node[0]\n"
                    "    if kind == 'IS_NULL':\n"
                    "        return row.get(node[1]) is None\n"
                    "    if kind == 'IS_NOT_NULL':\n"
                    "        return row.get(node[1]) is not None\n"
                    "    if kind == 'CMP':\n"
                    "        _, op, field, val = node\n"
                    "        actual = row.get(field)\n"
                    "        if op == '=':\n"
                    "            return actual == val\n"
                    "        if op == '!=':\n"
                    "            return actual != val\n"
                    "        if op == '>':\n"
                    "            return actual > val\n"
                    "        if op == '<':\n"
                    "            return actual < val\n"
                    "        if op == '>=':\n"
                    "            return actual >= val\n"
                    "        if op == '<=':\n"
                    "            return actual <= val\n"
                    "    if kind == 'NOT':\n"
                    "        return not bool(eval_node(node[1], row))\n"
                    "    if kind == 'AND':\n"
                    "        return bool(eval_node(node[1], row)) and bool(eval_node(node[2], row))\n"
                    "    if kind == 'OR':\n"
                    "        return bool(eval_node(node[1], row)) or bool(eval_node(node[2], row))\n"
                    "    raise ValueError(f'Unknown node: {node}')\n\n"
                    "def matches_row(expr: str, row: Mapping[str, Any]) -> bool:\n"
                    "    return eval_node(parse_expr(expr), row) is True\n"
                ),
                "tests/test_qfilter.py": (
                    "from qfilter.evaluator import matches_row\n\n"
                    "def test_precedence_not_and_or():\n"
                    "    assert matches_row('a = 1 OR b = 2 AND c = 3', {'a': 1, 'b': 9, 'c': 9}) is True\n"
                    "    assert matches_row('NOT a = 1 AND b = 2', {'a': 2, 'b': 2}) is True\n"
                    "    assert matches_row('NOT a = 1 AND b = 2', {'a': 1, 'b': 2}) is False\n\n"
                    "def test_three_valued_null_logic():\n"
                    "    assert matches_row('NOT x > 5', {'x': None}) is False\n"
                    "    assert matches_row('x > 5 OR y = 1', {'x': None, 'y': 1}) is True\n"
                    "    assert matches_row('x IS NULL AND y = 1', {'x': None, 'y': 1}) is True\n"
                ),
            },
            gold_patch_files={
                "qfilter/parser.py": (
                    "from typing import Any\n"
                    "from .lexer import tokenize\n\n"
                    "def parse_expr(expr: str) -> Any:\n"
                    "    tokens = tokenize(expr)\n"
                    "    pos = 0\n\n"
                    "    def peek() -> str | None:\n"
                    "        return tokens[pos] if pos < len(tokens) else None\n\n"
                    "    def consume() -> str:\n"
                    "        nonlocal pos\n"
                    "        tok = tokens[pos]\n"
                    "        pos += 1\n"
                    "        return tok\n\n"
                    "    def parse_or() -> Any:\n"
                    "        node = parse_and()\n"
                    "        while peek() and peek().upper() == 'OR':\n"
                    "            consume()\n"
                    "            node = ('OR', node, parse_and())\n"
                    "        return node\n\n"
                    "    def parse_and() -> Any:\n"
                    "        node = parse_not()\n"
                    "        while peek() and peek().upper() == 'AND':\n"
                    "            consume()\n"
                    "            node = ('AND', node, parse_not())\n"
                    "        return node\n\n"
                    "    def parse_not() -> Any:\n"
                    "        if peek() and peek().upper() == 'NOT':\n"
                    "            consume()\n"
                    "            return ('NOT', parse_not())\n"
                    "        return parse_primary()\n\n"
                    "    def parse_primary() -> Any:\n"
                    "        if peek() == '(':\n"
                    "            consume()\n"
                    "            node = parse_or()\n"
                    "            consume()\n"
                    "            return node\n"
                    "        field = consume()\n"
                    "        op = consume()\n"
                    "        if op.upper() == 'IS':\n"
                    "            nxt = consume().upper()\n"
                    "            if nxt == 'NOT':\n"
                    "                consume()\n"
                    "                return ('IS_NOT_NULL', field)\n"
                    "            return ('IS_NULL', field)\n"
                    "        val_tok = consume()\n"
                    "        val = int(val_tok) if val_tok.isdigit() else val_tok\n"
                    "        return ('CMP', op, field, val)\n\n"
                    "    return parse_or()\n"
                ),
                "qfilter/evaluator.py": (
                    "from typing import Any, Mapping\n"
                    "from .parser import parse_expr\n\n"
                    "def eval_node(node: Any, row: Mapping[str, Any]) -> bool | None:\n"
                    "    kind = node[0]\n"
                    "    if kind == 'IS_NULL':\n"
                    "        return row.get(node[1]) is None\n"
                    "    if kind == 'IS_NOT_NULL':\n"
                    "        return row.get(node[1]) is not None\n"
                    "    if kind == 'CMP':\n"
                    "        _, op, field, val = node\n"
                    "        actual = row.get(field)\n"
                    "        if actual is None:\n"
                    "            return None\n"
                    "        if op == '=':\n"
                    "            return actual == val\n"
                    "        if op == '!=':\n"
                    "            return actual != val\n"
                    "        if op == '>':\n"
                    "            return actual > val\n"
                    "        if op == '<':\n"
                    "            return actual < val\n"
                    "        if op == '>=':\n"
                    "            return actual >= val\n"
                    "        if op == '<=':\n"
                    "            return actual <= val\n"
                    "    if kind == 'NOT':\n"
                    "        val = eval_node(node[1], row)\n"
                    "        return None if val is None else (not val)\n"
                    "    if kind == 'AND':\n"
                    "        lhs = eval_node(node[1], row)\n"
                    "        rhs = eval_node(node[2], row)\n"
                    "        if lhs is False or rhs is False:\n"
                    "            return False\n"
                    "        if lhs is True and rhs is True:\n"
                    "            return True\n"
                    "        return None\n"
                    "    if kind == 'OR':\n"
                    "        lhs = eval_node(node[1], row)\n"
                    "        rhs = eval_node(node[2], row)\n"
                    "        if lhs is True or rhs is True:\n"
                    "            return True\n"
                    "        if lhs is False and rhs is False:\n"
                    "            return False\n"
                    "        return None\n"
                    "    raise ValueError(f'Unknown node: {node}')\n\n"
                    "def matches_row(expr: str, row: Mapping[str, Any]) -> bool:\n"
                    "    return eval_node(parse_expr(expr), row) is True\n"
                ),
            },
        )
    )

    tasks.append(
        AgentCodingTask(
            task_id="rate_limiter_token",
            category="multi_hunk_debug",
            split="dev",
            is_clean_control=False,
            title="Token-bucket rate limiter clock-skew clamp and retry_after calculation",
            prompt=(
                "Fix the token-bucket rate limiter bugs across `buckets.py` and `limiter.py`.\n"
                "Files you may edit:\n"
                "- ratelimit/buckets.py\n"
                "- ratelimit/limiter.py\n\n"
                "Requirements:\n"
                "1. In `ratelimit/buckets.py`, `refill(now)` must ignore backward clock jumps (`elapsed = max(0.0, now - self.last_refill)`), "
                "clamp `self.tokens` to `self.capacity`, and only advance `self.last_refill` if `now > self.last_refill`.\n"
                "2. In `ratelimit/limiter.py`, `check(key, cost=1.0)` must NOT deduct tokens when denied, and must return "
                "`(False, retry_after)` where `retry_after = (cost - bucket.tokens) / bucket.refill_rate` (or `0.0` when allowed).\n\n"
                "Verify by running: `pytest -q tests/test_ratelimit.py`"
            ),
            allowed_edit_files=("ratelimit/buckets.py", "ratelimit/limiter.py"),
            verify_command="pytest -q tests/test_ratelimit.py",
            files={
                "ratelimit/__init__.py": "",
                "ratelimit/buckets.py": (
                    "class TokenBucket:\n"
                    "    def __init__(self, capacity: float, refill_rate: float, start_time: float) -> None:\n"
                    "        self.capacity = capacity\n"
                    "        self.refill_rate = refill_rate\n"
                    "        self.tokens = capacity\n"
                    "        self.last_refill = start_time\n\n"
                    "    def refill(self, now: float) -> None:\n"
                    "        elapsed = now - self.last_refill\n"
                    "        self.tokens += elapsed * self.refill_rate\n"
                    "        self.last_refill = now\n"
                ),
                "ratelimit/limiter.py": (
                    "from typing import Callable\n"
                    "from .buckets import TokenBucket\n\n"
                    "class RateLimiter:\n"
                    "    def __init__(self, capacity: float, refill_rate: float, clock: Callable[[], float]) -> None:\n"
                    "        self.capacity = capacity\n"
                    "        self.refill_rate = refill_rate\n"
                    "        self.clock = clock\n"
                    "        self._buckets: dict[str, TokenBucket] = {}\n\n"
                    "    def check(self, key: str, cost: float = 1.0) -> tuple[bool, float]:\n"
                    "        now = self.clock()\n"
                    "        bucket = self._buckets.get(key)\n"
                    "        if bucket is None:\n"
                    "            bucket = TokenBucket(self.capacity, self.refill_rate, now)\n"
                    "            self._buckets[key] = bucket\n"
                    "        bucket.refill(now)\n"
                    "        bucket.tokens -= cost\n"
                    "        if bucket.tokens >= 0:\n"
                    "            return True, 0.0\n"
                    "        return False, 1.0\n"
                ),
                "tests/test_ratelimit.py": (
                    "import pytest\n"
                    "from ratelimit.limiter import RateLimiter\n\n"
                    "def test_clock_skew_cap_and_retry_after():\n"
                    "    t = [10.0]\n"
                    "    rl = RateLimiter(capacity=4.0, refill_rate=2.0, clock=lambda: t[0])\n"
                    "    t[0] = 20.0\n"
                    "    assert rl.check('u1', cost=3.0) == (True, 0.0)\n"
                    "    # Backward clock jump must not subtract tokens\n"
                    "    t[0] = 15.0\n"
                    "    ok, retry = rl.check('u1', cost=2.0)\n"
                    "    assert ok is False\n"
                    "    assert retry == pytest.approx(0.5)\n"
                    "    # Denied check must not consume the remaining 1.0 token\n"
                    "    assert rl.check('u1', cost=1.0) == (True, 0.0)\n"
                ),
            },
            gold_patch_files={
                "ratelimit/buckets.py": (
                    "class TokenBucket:\n"
                    "    def __init__(self, capacity: float, refill_rate: float, start_time: float) -> None:\n"
                    "        self.capacity = capacity\n"
                    "        self.refill_rate = refill_rate\n"
                    "        self.tokens = capacity\n"
                    "        self.last_refill = start_time\n\n"
                    "    def refill(self, now: float) -> None:\n"
                    "        if now <= self.last_refill:\n"
                    "            return\n"
                    "        elapsed = now - self.last_refill\n"
                    "        self.tokens = min(self.capacity, self.tokens + elapsed * self.refill_rate)\n"
                    "        self.last_refill = now\n"
                ),
                "ratelimit/limiter.py": (
                    "from typing import Callable\n"
                    "from .buckets import TokenBucket\n\n"
                    "class RateLimiter:\n"
                    "    def __init__(self, capacity: float, refill_rate: float, clock: Callable[[], float]) -> None:\n"
                    "        self.capacity = capacity\n"
                    "        self.refill_rate = refill_rate\n"
                    "        self.clock = clock\n"
                    "        self._buckets: dict[str, TokenBucket] = {}\n\n"
                    "    def check(self, key: str, cost: float = 1.0) -> tuple[bool, float]:\n"
                    "        now = self.clock()\n"
                    "        bucket = self._buckets.get(key)\n"
                    "        if bucket is None:\n"
                    "            bucket = TokenBucket(self.capacity, self.refill_rate, now)\n"
                    "            self._buckets[key] = bucket\n"
                    "        bucket.refill(now)\n"
                    "        if bucket.tokens >= cost:\n"
                    "            bucket.tokens -= cost\n"
                    "            return True, 0.0\n"
                    "        retry_after = (cost - bucket.tokens) / bucket.refill_rate\n"
                    "        return False, retry_after\n"
                ),
            },
        )
    )

    # ------------------------------------------------------------------
    # Category 4: clean_control (3 tasks — straightforward 1-file fixes)
    # ------------------------------------------------------------------
    tasks.append(
        AgentCodingTask(
            task_id="semver_sort",
            category="clean_control",
            split="diag",
            is_clean_control=True,
            title="SemVer pre-release ordering fix",
            prompt=(
                "Fix SemVer pre-release comparison in `verutil/semver.py`.\n"
                "File you may edit:\n"
                "- verutil/semver.py\n\n"
                "Requirement: A normal release (no pre-release suffix, e.g. `1.0.0`) must sort GREATER than "
                "any pre-release of the same major.minor.patch (e.g. `1.0.0-alpha.1` < `1.0.0-beta.2` < `1.0.0`), "
                "and numeric pre-release identifiers compare numerically (`alpha.2` < `alpha.10`).\n\n"
                "Verify by running: `pytest -q tests/test_semver.py`"
            ),
            allowed_edit_files=("verutil/semver.py",),
            verify_command="pytest -q tests/test_semver.py",
            files={
                "verutil/__init__.py": "",
                "verutil/semver.py": (
                    "def semver_sort_key(version: str) -> tuple:\n"
                    "    main, _, pre = version.partition('-')\n"
                    "    nums = tuple(int(x) for x in main.split('.'))\n"
                    "    return (nums, pre)\n"
                ),
                "tests/test_semver.py": (
                    "from verutil.semver import semver_sort_key\n\n"
                    "def test_semver_ordering():\n"
                    "    versions = ['1.0.0', '1.0.0-alpha.10', '1.0.0-alpha.2', '1.0.0-beta.1', '0.9.9']\n"
                    "    assert sorted(versions, key=semver_sort_key) == [\n"
                    "        '0.9.9', '1.0.0-alpha.2', '1.0.0-alpha.10', '1.0.0-beta.1', '1.0.0',\n"
                    "    ]\n"
                ),
            },
            gold_patch_files={
                "verutil/semver.py": (
                    "def semver_sort_key(version: str) -> tuple:\n"
                    "    main, _, pre = version.partition('-')\n"
                    "    nums = tuple(int(x) for x in main.split('.'))\n"
                    "    if not pre:\n"
                    "        return (nums, 1, ())\n"
                    "    parts = tuple((0, int(p)) if p.isdigit() else (1, p) for p in pre.split('.'))\n"
                    "    return (nums, 0, parts)\n"
                ),
            },
        )
    )

    tasks.append(
        AgentCodingTask(
            task_id="csv_dialect_norm",
            category="clean_control",
            split="diag",
            is_clean_control=True,
            title="CSV header normalization and blank row skipping",
            prompt=(
                "Fix `read_normalized_rows(text)` in `csvnorm/reader.py`.\n"
                "File you may edit:\n"
                "- csvnorm/reader.py\n\n"
                "Requirement: Strip whitespace and lowercase header names, strip whitespace from cell values, "
                "and skip rows where every cell is empty/whitespace.\n\n"
                "Verify by running: `pytest -q tests/test_csvnorm.py`"
            ),
            allowed_edit_files=("csvnorm/reader.py",),
            verify_command="pytest -q tests/test_csvnorm.py",
            files={
                "csvnorm/__init__.py": "",
                "csvnorm/reader.py": (
                    "import csv\n"
                    "import io\n\n"
                    "def read_normalized_rows(text: str) -> list[dict[str, str]]:\n"
                    "    reader = csv.DictReader(io.StringIO(text))\n"
                    "    return [dict(row) for row in reader]\n"
                ),
                "tests/test_csvnorm.py": (
                    "from csvnorm.reader import read_normalized_rows\n\n"
                    "def test_header_norm_and_blank_skip():\n"
                    "    raw = ' Name , Role \\n Alice , Admin \\n  ,  \\n Bob , User \\n'\n"
                    "    assert read_normalized_rows(raw) == [\n"
                    "        {'name': 'Alice', 'role': 'Admin'},\n"
                    "        {'name': 'Bob', 'role': 'User'},\n"
                    "    ]\n"
                ),
            },
            gold_patch_files={
                "csvnorm/reader.py": (
                    "import csv\n"
                    "import io\n\n"
                    "def read_normalized_rows(text: str) -> list[dict[str, str]]:\n"
                    "    reader = csv.DictReader(io.StringIO(text))\n"
                    "    rows: list[dict[str, str]] = []\n"
                    "    for row in reader:\n"
                    "        norm = {\n"
                    "            k.strip().lower(): (v.strip() if v is not None else '')\n"
                    "            for k, v in row.items()\n"
                    "            if k is not None\n"
                    "        }\n"
                    "        if any(norm.values()):\n"
                    "            rows.append(norm)\n"
                    "    return rows\n"
                ),
            },
        )
    )

    tasks.append(
        AgentCodingTask(
            task_id="retry_backoff",
            category="clean_control",
            split="dev",
            is_clean_control=True,
            title="Exponential backoff cap and zero-attempt guard",
            prompt=(
                "Fix `compute_backoff(attempt, base_delay, max_delay)` in `retryutil/backoff.py`.\n"
                "File you may edit:\n"
                "- retryutil/backoff.py\n\n"
                "Requirement: Raise `ValueError` for `attempt < 0`; compute `base_delay * (2 ** attempt)` "
                "capped at `max_delay`.\n\n"
                "Verify by running: `pytest -q tests/test_backoff.py`"
            ),
            allowed_edit_files=("retryutil/backoff.py",),
            verify_command="pytest -q tests/test_backoff.py",
            files={
                "retryutil/__init__.py": "",
                "retryutil/backoff.py": (
                    "def compute_backoff(attempt: int, base_delay: float = 0.5, max_delay: float = 10.0) -> float:\n"
                    "    return base_delay * (attempt + 1)\n"
                ),
                "tests/test_backoff.py": (
                    "import pytest\n"
                    "from retryutil.backoff import compute_backoff\n\n"
                    "def test_backoff_exponential_and_cap():\n"
                    "    assert compute_backoff(0, 0.5, 5.0) == 0.5\n"
                    "    assert compute_backoff(3, 0.5, 5.0) == 4.0\n"
                    "    assert compute_backoff(5, 0.5, 5.0) == 5.0\n"
                    "    with pytest.raises(ValueError):\n"
                    "        compute_backoff(-1)\n"
                ),
            },
            gold_patch_files={
                "retryutil/backoff.py": (
                    "def compute_backoff(attempt: int, base_delay: float = 0.5, max_delay: float = 10.0) -> float:\n"
                    "    if attempt < 0:\n"
                    "        raise ValueError('attempt must be non-negative')\n"
                    "    return min(max_delay, base_delay * (2 ** attempt))\n"
                ),
            },
        )
    )

    return tuple(tasks)


OPENCODE_PILOT_TASKS: tuple[AgentCodingTask, ...] = _build_opencode_pilot_tasks()


def load_agent_suite(
    suite_id: str = OPENCODE_PILOT_SUITE_ID,
    *,
    split: Optional[str] = None,
    task_ids: Optional[Sequence[str]] = None,
) -> tuple[AgentCodingTask, ...]:
    """Load a deterministic agent coding suite filtered by split or task_ids."""
    if suite_id != OPENCODE_PILOT_SUITE_ID:
        raise ValueError(f"Unsupported agent suite: {suite_id!r} (expected {OPENCODE_PILOT_SUITE_ID!r})")
    selected = list(OPENCODE_PILOT_TASKS)
    if split is not None:
        if split not in ("diag", "dev", "all"):
            raise ValueError(f"Unsupported split: {split!r}")
        if split != "all":
            selected = [t for t in selected if t.split == split]
    if task_ids is not None:
        wanted = set(task_ids)
        selected = [t for t in selected if t.task_id in wanted]
    if not selected:
        raise ValueError("No tasks selected for agent suite")
    return tuple(selected)


def _synth_module_block(module_idx: int, task_seed: str) -> str:
    """Generate a realistic, non-repetitive Python module snippet for prior OpenCode turns."""
    # Vary identifiers/logic per block so the prefix itself has realistic entropy
    # and never triggers false paragraph-repeat signals.
    digest = hashlib.sha256(f"{task_seed}:mod:{module_idx}".encode("utf-8")).hexdigest()
    svc = f"service_{module_idx:03d}_{digest[:6]}"
    fields = [f"metric_{k}_{digest[k : k + 4]}" for k in range(1, 9)]
    lines = [
        f"# Module: platform/{svc}/pipeline.py (rev {digest[:10]})",
        "from __future__ import annotations",
        "from dataclasses import dataclass, field",
        "from typing import Any, Mapping, Sequence",
        "",
        "@dataclass",
        f"class {svc.title().replace('_', '')}State:",
        f"    shard_id: int = {module_idx}",
        f"    revision_tag: str = '{digest[:12]}'",
    ]
    for idx, fname in enumerate(fields):
        lines.append(f"    {fname}: int = {(module_idx * 17 + idx * 31) % 997}")
    lines.extend([
        "    audit_trail: list[str] = field(default_factory=list)",
        "",
        f"def reconcile_{svc}(records: Sequence[Mapping[str, Any]], threshold: int = {10 + (module_idx % 50)}) -> dict[str, Any]:",
        "    accepted: list[str] = []",
        "    rejected: list[tuple[str, str]] = []",
        "    running_checksum = 0",
        "    for idx, rec in enumerate(records):",
        "        key = str(rec.get('id', f'row-{idx}'))",
        f"        weight = int(rec.get('{fields[0]}', 0)) + int(rec.get('{fields[1]}', 0))",
        f"        penalty = int(rec.get('{fields[2]}', 0)) - int(rec.get('{fields[3]}', 0))",
        "        score = weight * 3 - penalty",
        "        if score < threshold:",
        "            rejected.append((key, f'below_threshold:{score}<{threshold}'))",
        "            continue",
        "        running_checksum = (running_checksum * 131 + score + idx) & 0xFFFFFFFF",
        "        accepted.append(key)",
        "    return {",
        f"        'service': '{svc}',",
        f"        'revision': '{digest[:12]}',",
        "        'accepted_count': len(accepted),",
        "        'rejected_count': len(rejected),",
        "        'checksum': running_checksum,",
        "    }",
        "",
        f"def verify_{svc}_invariants(payload: Mapping[str, Any]) -> bool:",
        "    if payload.get('accepted_count', -1) < 0:",
        "        return False",
        f"    return payload.get('revision') == '{digest[:12]}'",
    ])
    return "\n".join(lines)


def build_long_context_prefix_messages(
    *,
    task: AgentCodingTask,
    target_context_tokens: int,
    token_counter: Optional[Callable[[str], int]] = None,
    chars_per_token_estimate: float = 2.45,
) -> tuple[list[dict[str, Any]], int]:
    """Synthesize realistic prior OpenCode multi-turn history up to ``target_context_tokens``.

    Generates alternating orchestrator delegations + ``coder-local`` ``read``/``edit``/``bash``
    tool turns + realistic file/test outputs from earlier sprint tasks so the model enters
    the real task at ~64K/128K/196K-205K tokens with an authentic OpenCode tool-call state
    distribution (not flat dummy text).

    When ``token_counter`` is supplied, the first sprint bundle is measured once to calibrate
    the exact chars-per-token density (including ChatML/tool-call template overhead) for the
    active model's tokenizer.

    Returns ``(messages, estimated_or_exact_tokens)``.
    """
    if target_context_tokens <= 0:
        return [], 0

    calibrated_cpt: Optional[float] = None
    # Per-bundle overhead for 6 ChatML messages + Jinja tool_call/tool_response wrappers
    _TEMPLATE_OVERHEAD_PER_BUNDLE = 96

    def _bundle_plain_text(bundle: Sequence[dict[str, Any]]) -> str:
        parts: list[str] = []
        for msg in bundle:
            parts.append(str(msg.get("role") or ""))
            if msg.get("content"):
                parts.append(str(msg["content"]))
            for tc in msg.get("tool_calls") or ():
                fn = tc.get("function") or {}
                parts.append(f"{fn.get('name', '')} {fn.get('arguments', '')}")
        return "\n".join(parts)

    def _count_bundle(bundle: Sequence[dict[str, Any]]) -> int:
        nonlocal calibrated_cpt
        plain = _bundle_plain_text(bundle)
        if token_counter is not None and calibrated_cpt is None:
            try:
                measured = max(1, int(token_counter(plain))) + _TEMPLATE_OVERHEAD_PER_BUNDLE
                calibrated_cpt = max(1.2, min(6.0, len(plain) / measured))
                return measured
            except Exception:  # noqa: BLE001
                calibrated_cpt = chars_per_token_estimate
        cpt = calibrated_cpt if calibrated_cpt is not None else chars_per_token_estimate
        return max(1, int(round(len(plain) / cpt)))

    messages: list[dict[str, Any]] = []
    total_tokens = 0
    sprint_idx = 0

    # Reserve ~6% margin for system prompt + tool schemas + current task prompt
    budget = max(0, int(target_context_tokens * 0.94))

    while total_tokens < budget:
        sprint_idx += 1
        call_read_id = f"hist_read_{sprint_idx}"
        call_bash_id = f"hist_bash_{sprint_idx}"
        # Bundle 4 distinct module snippets per prior sprint read so 200K builds in ~50 realistic turns
        # (fast to serialize and closely mimics real multi-file OpenCode sessions).
        blocks = [_synth_module_block(sprint_idx * 4 + k, task.task_id) for k in range(4)]
        file_content = "\n\n".join(blocks)
        numbered_lines = "\n".join(f"{i + 1:05d}| {line}" for i, line in enumerate(file_content.splitlines()))
        rel_path = f"platform/sprint_{sprint_idx:03d}/pipeline.py"

        user_msg = {
            "role": "user",
            "content": (
                f"Prior sprint task #{sprint_idx}: inspect `{rel_path}`, confirm invariant check "
                f"for shard {sprint_idx * 4}, and run `pytest -q tests/test_sprint_{sprint_idx:03d}.py`."
            ),
        }
        asst_read = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": call_read_id,
                    "type": "function",
                    "function": {
                        "name": "read",
                        "arguments": json.dumps({"filePath": rel_path, "offset": 1, "limit": 240}),
                    },
                }
            ],
        }
        tool_read = {
            "role": "tool",
            "tool_call_id": call_read_id,
            "name": "read",
            "content": numbered_lines,
        }
        asst_bash = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": call_bash_id,
                    "type": "function",
                    "function": {
                        "name": "bash",
                        "arguments": json.dumps(
                            {"command": f"pytest -q tests/test_sprint_{sprint_idx:03d}.py"}
                        ),
                    },
                }
            ],
        }
        tool_bash = {
            "role": "tool",
            "tool_call_id": call_bash_id,
            "name": "bash",
            "content": f"exit_code: 0\nstdout:\n3 passed in 0.{11 + (sprint_idx % 80):02d}s\nstderr:\n",
        }
        asst_done = {
            "role": "assistant",
            "content": "Done",
        }

        turn_bundle = [user_msg, asst_read, tool_read, asst_bash, tool_bash, asst_done]
        bundle_tokens = _count_bundle(turn_bundle)

        if total_tokens + bundle_tokens > budget and messages:
            # Trim the final read payload proportionally to hit target_context_tokens tightly
            remaining = budget - total_tokens
            cpt = calibrated_cpt if calibrated_cpt is not None else chars_per_token_estimate
            if remaining > 400:
                char_budget = max(256, int(remaining * cpt) - 500)
                tool_read["content"] = numbered_lines[:char_budget]
                bundle_tokens = _count_bundle(turn_bundle)
                messages.extend(turn_bundle)
                total_tokens += bundle_tokens
            break

        messages.extend(turn_bundle)
        total_tokens += bundle_tokens

    return messages, total_tokens
