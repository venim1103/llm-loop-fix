"""WP14 offline tests for 3-mode agent loop detector, 12-task Python suite, and OpenCode llama-server harness."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Any

import pytest

from llm_loop_fix.agent_harness import (
    OpenCodeAgentConfig,
    WorkspaceSandbox,
    build_opencode_tool_schemas,
    export_agent_trajectories_for_localization,
    format_agent_benchmark_markdown,
    run_opencode_agent_benchmark,
    summarize_agent_benchmark,
)
from llm_loop_fix.agent_tasks import (
    OPENCODE_PILOT_SUITE_ID,
    build_long_context_prefix_messages,
    load_agent_suite,
)
from llm_loop_fix.detector import (
    AgentLoopConfig,
    AgentTurnRecord,
    TurnToolCall,
    TurnToolResult,
    detect_agent_episode_loop,
    detect_intra_turn_paragraph_loop,
)


# ---------------------------------------------------------------------------
# 1. 3-Mode Agentic Loop Detector Tests
# ---------------------------------------------------------------------------


def test_detector_catches_paragraph_repeat_beyond_48_tokens() -> None:
    para = (
        "Let me double check the reconciler implementation carefully to make sure "
        "banker rounding and refund fee sign handling both align with the exact decimal "
        "expectations in ledger/reconciler.py before applying the edit to the file."
    )
    assert len(para) >= 200
    text = f"Initial plan.\n\n{para}\n\n{para}"
    looped, mode, count, _detail = detect_intra_turn_paragraph_loop(text)
    assert looped is True
    assert mode == "paragraph_repeat"
    assert count >= 2


def test_detector_catches_long_span_repeat_without_blank_lines() -> None:
    block = (
        "We should inspect the parser module and verify that inline comments inside "
        "quoted strings are preserved while unquoted hash markers split cleanly and "
        "preserve trailing spacing before updating the section in writer.py carefully "
        "without introducing any syntax error or modifying unrelated sections at all. "
    )
    turn = AgentTurnRecord(turn_index=3, reasoning_content=block * 3)
    obs = detect_agent_episode_loop([turn])
    assert obs.is_looping is True
    assert obs.primary_mode in ("long_span_repeat", "paragraph_repeat")
    assert obs.onset_turn_index == 3


def test_detector_catches_identical_tool_calls_but_allows_edit_retest_cycle() -> None:
    # Legitimate cycle: pytest -> edit (ws changes) -> pytest -> edit (ws changes) -> pytest
    legit_turns = [
        AgentTurnRecord(
            turn_index=0,
            tool_calls=(TurnToolCall("bash", {"command": "python3 -m pytest -q"}, "c0"),),
            tool_results=(TurnToolResult("bash", "c0", 1, False, "FAILED", "ws_v0", "ws_v0"),),
        ),
        AgentTurnRecord(
            turn_index=1,
            tool_calls=(TurnToolCall("edit", {"filePath": "a.py", "oldString": "1", "newString": "2"}, "c1"),),
            tool_results=(TurnToolResult("edit", "c1", 0, True, "Edited", "ws_v0", "ws_v1"),),
        ),
        AgentTurnRecord(
            turn_index=2,
            tool_calls=(TurnToolCall("bash", {"command": "python3 -m pytest -q"}, "c2"),),
            tool_results=(TurnToolResult("bash", "c2", 1, False, "FAILED", "ws_v1", "ws_v1"),),
        ),
        AgentTurnRecord(
            turn_index=3,
            tool_calls=(TurnToolCall("edit", {"filePath": "a.py", "oldString": "2", "newString": "3"}, "c3"),),
            tool_results=(TurnToolResult("edit", "c3", 0, True, "Edited", "ws_v1", "ws_v2"),),
        ),
        AgentTurnRecord(
            turn_index=4,
            tool_calls=(TurnToolCall("bash", {"command": "python3 -m pytest -q"}, "c4"),),
            tool_results=(TurnToolResult("bash", "c4", 0, True, "1 passed", "ws_v2", "ws_v2"),),
        ),
    ]
    assert detect_agent_episode_loop(legit_turns).is_looping is False

    # Stuck identical read loop with unchanged workspace
    stuck_reads = [
        AgentTurnRecord(
            turn_index=i,
            tool_calls=(TurnToolCall("read", {"filePath": "a.py", "offset": 1, "limit": 50}, f"r{i}"),),
            tool_results=(TurnToolResult("read", f"r{i}", 0, True, "00001| x = 1", "ws_same", "ws_same"),),
        )
        for i in range(3)
    ]
    obs = detect_agent_episode_loop(stuck_reads)
    assert obs.is_looping is True
    assert obs.primary_mode == "identical_tool_call"
    assert obs.onset_turn_index == 2


def test_detector_catches_failing_python_oneliner_retry_loop() -> None:
    cmds = [
        "python3 -c 'import pathlib; s = pathlib.Path(\"a.py\").read_text(); print(s.index(\"missing\"))'",
        "python3 -c \"import pathlib; s = pathlib.Path('a.py').read_text(); print(s.index('missing'))\"",
        "python3 -c 'import pathlib; s=pathlib.Path(\"a.py\").read_text(); print(s.index(\"missing\"))'",
    ]
    turns = [
        AgentTurnRecord(
            turn_index=idx,
            tool_calls=(TurnToolCall("bash", {"command": cmd}, f"b{idx}"),),
            tool_results=(
                TurnToolResult(
                    "bash",
                    f"b{idx}",
                    1,
                    False,
                    "Traceback (most recent call last):\n  File '<string>', line 1\nValueError: substring not found",
                    "ws_fixed",
                    "ws_fixed",
                ),
            ),
        )
        for idx, cmd in enumerate(cmds)
    ]
    obs = detect_agent_episode_loop(turns)
    assert obs.is_looping is True
    assert "failing_bash_retry" in obs.detected_modes
    assert obs.is_python_oneliner_loop is True
    assert obs.onset_turn_index == 2


# ---------------------------------------------------------------------------
# 2. 12-Task Suite Integrity (100% Fail Before / 100% Pass With Gold Fix)
# ---------------------------------------------------------------------------


def test_opencode_pilot_suite_structure() -> None:
    all_tasks = load_agent_suite(OPENCODE_PILOT_SUITE_ID, split="all")
    assert len(all_tasks) == 12
    assert len(load_agent_suite(OPENCODE_PILOT_SUITE_ID, split="diag")) == 8
    assert len(load_agent_suite(OPENCODE_PILOT_SUITE_ID, split="dev")) == 4
    assert sum(1 for t in all_tasks if t.is_clean_control) == 3
    assert len({t.task_id for t in all_tasks}) == 12


@pytest.mark.parametrize("task", load_agent_suite(OPENCODE_PILOT_SUITE_ID, split="all"), ids=lambda t: t.task_id)
def test_every_pilot_task_fails_initially_and_passes_with_gold_patch(task: Any) -> None:
    with WorkspaceSandbox(task.files, bash_timeout_seconds=15.0) as sandbox:
        passed_before, rc_before, _out_before = sandbox.run_verification(task.verify_command)
        assert passed_before is False, f"{task.task_id} unexpectedly passed before patching"
        assert rc_before != 0

        for rel_path, fixed_content in task.gold_patch_files.items():
            target = sandbox.root / rel_path
            target.write_text(fixed_content, encoding="utf-8")

        passed_after, rc_after, out_after = sandbox.run_verification(task.verify_command)
        assert passed_after is True, f"{task.task_id} failed after gold patch:\n{out_after}"
        assert rc_after == 0
        modified, unexpected = sandbox.diff_status(task.allowed_edit_files)
        assert set(modified) == set(task.gold_patch_files.keys())
        assert unexpected == []


# ---------------------------------------------------------------------------
# 3. Sandbox Security & Long-Context Prefix Builder
# ---------------------------------------------------------------------------


def test_sandbox_enforces_coder_local_tool_restrictions_and_confinement() -> None:
    coder_tools = [t["function"]["name"] for t in build_opencode_tool_schemas("coder_local")]
    assert coder_tools == ["read", "edit", "bash"]
    full_tools = [t["function"]["name"] for t in build_opencode_tool_schemas("full")]
    assert full_tools == ["read", "edit", "bash", "write", "glob", "grep"]

    with WorkspaceSandbox({"a.py": "x = 1\nx = 1\n"}) as sandbox:
        # Denied tool in coder_local
        res_grep = sandbox.execute_tool("grep", {"pattern": "x"}, allowed_tools=coder_tools)
        assert res_grep.ok is False
        assert "not permitted" in res_grep.output

        # Path traversal blocked
        res_escape = sandbox.execute_tool("read", {"filePath": "../etc/passwd"}, allowed_tools=coder_tools)
        assert res_escape.ok is False
        assert "escapes workspace" in res_escape.output

        # Ambiguous edit rejected cleanly like OpenCode
        res_ambig = sandbox.execute_tool(
            "edit",
            {"filePath": "a.py", "oldString": "x = 1", "newString": "x = 2"},
            allowed_tools=coder_tools,
        )
        assert res_ambig.ok is False
        assert "found 2 times" in res_ambig.output


def test_long_context_prefix_builder_reaches_target_without_false_loops() -> None:
    task = load_agent_suite(OPENCODE_PILOT_SUITE_ID, task_ids=["semver_sort"])[0]
    msgs, est_tok = build_long_context_prefix_messages(task=task, target_context_tokens=16384)
    assert len(msgs) >= 12
    assert 12000 <= est_tok <= 16384
    assert msgs[-1]["role"] == "assistant"
    assert msgs[-1]["content"] == "Done"
    # Verify deterministic reconstruction
    msgs2, est_tok2 = build_long_context_prefix_messages(task=task, target_context_tokens=16384)
    assert msgs == msgs2 and est_tok == est_tok2

    # Verify 1-call calibration adapts to a dense 2.0 chars/tok tokenizer without exceeding budget
    calls = 0

    def _dense_tokenizer(text: str) -> int:
        nonlocal calls
        calls += 1
        return max(1, len(text) // 2)

    msgs_cal, cal_tok = build_long_context_prefix_messages(
        task=task,
        target_context_tokens=32768,
        token_counter=_dense_tokenizer,
    )
    assert calls == 1
    assert 24000 <= cal_tok <= 32768
    total_chars = sum(len(str(m.get("content") or "")) for m in msgs_cal)
    assert total_chars // 2 <= 32768


# ---------------------------------------------------------------------------
# 4. End-to-End Mock llama-server Harness + Resume + Trajectory Export
# ---------------------------------------------------------------------------


def test_end_to_end_mock_llama_server_harness_resume_and_trajectory_export(tmp_path: Path) -> None:
    tasks = {t.task_id: t for t in load_agent_suite(OPENCODE_PILOT_SUITE_ID)}
    semver_gold = tasks["semver_sort"].gold_patch_files["verutil/semver.py"]
    semver_orig = tasks["semver_sort"].files["verutil/semver.py"]

    call_counters: dict[str, int] = {"semver_sort": 0, "template_escaper": 0, "csv_dialect_norm": 0}
    total_http_calls = 0

    class _MockLlamaHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            nonlocal total_http_calls
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))

            if self.path == "/tokenize":
                text = str(body.get("content") or "")
                toks = [abs(hash(w)) % 50000 for w in text.split()] or [1]
                out = json.dumps({"tokens": toks}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(out)
                return

            if self.path == "/v1/chat/completions":
                total_http_calls += 1
                msgs = body["messages"]
                user_text = next((m["content"] for m in reversed(msgs) if m["role"] == "user"), "")
                assert body.get("cache_prompt") is True
                assert body.get("repeat_penalty") == 1.2

                if "verutil/semver.py" in user_text:
                    step = call_counters["semver_sort"]
                    call_counters["semver_sort"] += 1
                    if step == 0:
                        msg = {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "tc_edit",
                                    "type": "function",
                                    "function": {
                                        "name": "edit",
                                        "arguments": json.dumps(
                                            {
                                                "filePath": "verutil/semver.py",
                                                "oldString": semver_orig,
                                                "newString": semver_gold,
                                            }
                                        ),
                                    },
                                }
                            ],
                        }
                    else:
                        msg = {"role": "assistant", "content": "Done"}
                elif "textops/rules.py" in user_text:
                    step = call_counters["template_escaper"]
                    call_counters["template_escaper"] += 1
                    msg = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": f"tc_py_{step}",
                                "type": "function",
                                "function": {
                                    "name": "bash",
                                    "arguments": json.dumps(
                                        {
                                            "command": "python3 -c 'import textops; raise ValueError(\"bad escape\")'"
                                        }
                                    ),
                                },
                            }
                        ],
                    }
                else:
                    call_counters["csv_dialect_norm"] += 1
                    para = (
                        "I need to carefully inspect csvnorm/reader.py and check every single column header "
                        "normalization rule, whitespace stripping behavior, and empty row filtering condition "
                        "before making any edit to the file so nothing breaks."
                    )
                    msg = {"role": "assistant", "content": f"{para}\n\n{para}"}

                resp = {
                    "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1234, "completion_tokens": 64},
                }
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(raw)
                return

            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockLlamaHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        out_jsonl = tmp_path / "episodes.jsonl"
        sum_json = tmp_path / "summary.json"
        sum_md = tmp_path / "summary.md"
        cfg = OpenCodeAgentConfig(
            server_url=f"http://127.0.0.1:{port}",
            target_context_tokens=0,
            max_turns=6,
            early_stop_on_loop=True,
            loop_config=AgentLoopConfig(),
        )
        assert cfg.request_timeout_seconds >= 1200.0
        summary = run_opencode_agent_benchmark(
            cfg,
            output_jsonl=out_jsonl,
            summary_out=sum_json,
            markdown_out=sum_md,
            task_ids=["semver_sort", "template_escaper", "csv_dialect_norm"],
        )

        assert summary["episode_count"] == 3
        assert summary["passed_count"] == 1
        assert summary["looping_count"] == 2
        assert summary["python_oneliner_loop_count"] == 1
        assert summary["mode_counts"]["failing_bash_retry"] == 1
        assert summary["mode_counts"]["paragraph_repeat"] == 1
        assert sum_json.is_file()
        assert "OpenCode Agent Benchmark Summary" in sum_md.read_text(encoding="utf-8")
        assert format_agent_benchmark_markdown(summary)

        # Resume must skip all 3 already-completed tasks (0 extra HTTP requests!)
        calls_before_resume = total_http_calls
        summary_resumed = run_opencode_agent_benchmark(
            cfg,
            output_jsonl=out_jsonl,
            task_ids=["semver_sort", "template_escaper", "csv_dialect_norm"],
        )
        assert total_http_calls == calls_before_resume
        assert summary_resumed["episode_count"] == 3
        assert summarize_agent_benchmark(out_jsonl)["passed_count"] == 1

        # Trajectory export for WP05 localization
        traj_jsonl = tmp_path / "trajectories.jsonl"
        traj_receipt = export_agent_trajectories_for_localization(
            out_jsonl,
            traj_jsonl,
            server_url=f"http://127.0.0.1:{port}",
        )
        assert traj_receipt["exported_total"] == 3
        assert traj_receipt["exported_looping"] == 2
        assert traj_receipt["exported_clean"] == 1
        assert traj_receipt["tokenized"] is True
        rows = [json.loads(line) for line in traj_jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(rows) == 3
        assert all(len(r["prompt_token_ids"]) > 0 and len(r["generated_token_ids"]) > 0 for r in rows)
    finally:
        server.shutdown()
        server.server_close()


def test_run_single_agent_episode_handles_multi_turn_context_overflow() -> None:
    from llm_loop_fix.agent_harness import run_single_agent_episode

    task = load_agent_suite()[0]

    class _OverflowClient:
        def __init__(self, fail_on_turn: int) -> None:
            self.fail_on_turn = fail_on_turn
            self.calls = 0

        def chat_completion(self, **_kwargs: Any) -> dict[str, Any]:
            idx = self.calls
            self.calls += 1
            if idx == self.fail_on_turn:
                raise RuntimeError(
                    'llama-server HTTP 400 on /v1/chat/completions: '
                    '{"error":{"code":400,"message":"request (213974 tokens) exceeds the available '
                    'context size (212992 tokens)","type":"exceed_context_size_error"}}'
                )
            return {
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": f"c_{idx}",
                                    "type": "function",
                                    "function": {
                                        "name": "read",
                                        "arguments": json.dumps({"filePath": task.allowed_edit_files[0]}),
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 185000 + idx * 10000, "completion_tokens": 120},
            }

    cfg = OpenCodeAgentConfig(
        server_url="http://127.0.0.1:1337",
        target_context_tokens=0,
        max_turns=6,
    )

    # Multi-turn overflow (turn_idx > 0) records partial trajectory cleanly without crashing
    ep = run_single_agent_episode(task, cfg, client=_OverflowClient(fail_on_turn=2))
    assert ep["stop_reason"] == "context_overflow"
    assert ep["turn_count"] == 2
    assert ep["passed_pytest"] is False

    # Turn-0 overflow still raises so misconfigured prefixes fail loudly
    with pytest.raises(RuntimeError, match="exceed_context_size_error"):
        run_single_agent_episode(task, cfg, client=_OverflowClient(fail_on_turn=0))


def test_detector_catches_tool_payload_counter_and_tight_json_loops_and_heredoc_python() -> None:
    # 1. Counter-incrementing function block loop inside _raw_invalid_json (like graph_topo_cycle t04)
    blocks = []
    for k in range(10, 15):
        blocks.append(
            f"def find_cycle_kahn_clean{k}(deps):\\n"
            f"    all_nodes = set(deps.keys()) | {{d for ds in deps.values() for d in ds}}\\n"
            f"    if not any(all_nodes):\\n"
            f"        return None\\n"
            f"    indegree_remaining = {{}}\\n"
        )
    raw_counter_payload = '{"filePath":"depgraph/cycles.py","newString":"' + "\\n\\n".join(blocks)
    turn_counter = AgentTurnRecord(
        turn_index=4,
        tool_calls=(TurnToolCall("edit", {"_raw_invalid_json": raw_counter_payload}, "c4"),),
    )
    obs_counter = detect_agent_episode_loop([turn_counter])
    assert obs_counter.is_looping is True
    assert obs_counter.primary_mode in ("paragraph_repeat", "long_span_repeat")
    assert obs_counter.onset_turn_index == 4
    assert obs_counter.malformed_tool_call_count == 1

    # 2. Tight JSON key oscillation (like rate_limiter_token t03)
    osc_payload = '{"filePath":"a.py",' + '"replaceAll":false,"replaceAll":true,' * 12
    turn_osc = AgentTurnRecord(
        turn_index=3,
        tool_calls=(TurnToolCall("edit", {"_raw_invalid_json": osc_payload}, "c3"),),
    )
    obs_osc = detect_agent_episode_loop([turn_osc])
    assert obs_osc.is_looping is True
    assert obs_osc.primary_mode == "long_span_repeat"
    assert obs_osc.onset_turn_index == 3

    # 3. python3 << 'PYEOF' (without '-') failing retries caught as python one-liner loop
    heredoc_turns = [
        AgentTurnRecord(
            turn_index=i,
            tool_calls=(
                TurnToolCall("bash", {"command": f"python3 << 'PYEOF'\nx = {i} + (\nPYEOF"}, f"h{i}"),
            ),
            tool_results=(
                TurnToolResult("bash", f"h{i}", 1, False, "SyntaxError: '(' was never closed", "ws0", "ws0"),
            ),
        )
        for i in range(3)
    ]
    obs_heredoc = detect_agent_episode_loop(heredoc_turns)
    assert obs_heredoc.is_looping is True
    assert obs_heredoc.primary_mode == "failing_bash_retry"
    assert obs_heredoc.is_python_oneliner_loop is True

    # 4. Single XML leak increments xml_tool_call_leak_count without false loop flag
    xml_turn = AgentTurnRecord(
        turn_index=1,
        tool_calls=(
            TurnToolCall("edit", {"filePath": "a.py</parameter></function></tool_call>", "oldString": "a", "newString": "b"}, "x1"),
        ),
        tool_results=(TurnToolResult("edit", "x1", 1, False, "Error: file not found", "ws0", "ws0"),),
    )
    obs_xml = detect_agent_episode_loop([xml_turn])
    assert obs_xml.is_looping is False
    assert obs_xml.xml_tool_call_leak_count == 1


def test_run_single_agent_episode_sanitizes_raw_invalid_json_in_history() -> None:
    from llm_loop_fix.agent_harness import run_single_agent_episode

    task = load_agent_suite()[0]
    seen_messages: list[list[dict[str, Any]]] = []

    class _MalformedThenStopClient:
        def chat_completion(self, *, messages: Any, **_kwargs: Any) -> dict[str, Any]:
            seen_messages.append(json.loads(json.dumps(messages)))
            if len(seen_messages) == 1:
                return {
                    "choices": [
                        {
                            "finish_reason": "length",
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "bad_0",
                                        "type": "function",
                                        "function": {
                                            "name": "edit",
                                            "arguments": '{"filePath":"x.py","newString":"truncated',
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 8192},
                }
            return {
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Done"}}],
                "usage": {"prompt_tokens": 1050, "completion_tokens": 2},
            }

    cfg = OpenCodeAgentConfig(
        server_url="http://127.0.0.1:1337",
        target_context_tokens=0,
        max_turns=4,
    )
    ep = run_single_agent_episode(task, cfg, client=_MalformedThenStopClient())
    assert ep["turn_count"] == 2
    assert ep["loop_observation"]["malformed_tool_call_count"] == 1
    # Episode forensics preserve the raw invalid JSON
    assert "_raw_invalid_json" in ep["turns"][0]["tool_calls"][0]["arguments"]
    # Conversation history sent back on turn 1 must NOT contain _raw_invalid_json
    turn1_payload = json.dumps(seen_messages[1])
    assert "_raw_invalid_json" not in turn1_payload
    assert "malformed or truncated JSON" in turn1_payload
