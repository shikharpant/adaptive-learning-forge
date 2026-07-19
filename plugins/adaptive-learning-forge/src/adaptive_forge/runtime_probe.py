"""Black-box stdio verification for a generated adaptive tutor plugin.

This file is copied into generated plugins.  It deliberately drives the MCP
through its public protocol instead of importing the server implementation.
The synthetic judgments exercise state transitions; they are not semantic or
psychometric validation of the packaged course.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


EXPECTED_TOOLS = {
    "get_progress",
    "request_hint",
    "reset_local_student",
    "select_recommended_skill",
    "start_or_resume",
    "submit_model_artifact",
    "submit_onboarding",
    "submit_student_response",
}
PRIVATE_KEYS = {
    "acceptable_answers",
    "adjudication_payload",
    "candidate_contract",
    "contract_key",
    "first_judgment",
    "internal_artifact_id",
    "reset_token",
    "response_text",
    "rubric",
    "scoring_contract",
    "second_judgment",
    "student_response_delimited",
    "worked_solution",
}
EXPECTED_SCHEMA = "adaptive-learning-transition:v5"
EXPECTED_PROTOCOL = "adaptive-codex-tutor:v5"


def _all_keys(value: object) -> set[str]:
    if isinstance(value, dict):
        keys = set(value)
        for child in value.values():
            keys.update(_all_keys(child))
        return keys
    if isinstance(value, list):
        keys: set[str] = set()
        for child in value:
            keys.update(_all_keys(child))
        return keys
    return set()


def _content(result: object) -> dict:
    if getattr(result, "isError", False):
        details = " ".join(getattr(block, "text", "") for block in getattr(result, "content", []))
        raise AssertionError(f"MCP tool returned an error: {details[:500]}")
    value = getattr(result, "structuredContent", None)
    if not isinstance(value, dict):
        raise AssertionError("MCP tool did not return structured content")
    return value


def _assert_transition(value: dict, *, expected_kind: str | None = None) -> dict:
    if value.get("schema_version") != EXPECTED_SCHEMA:
        raise AssertionError("unexpected transition schema")
    if value.get("orchestration_protocol") != EXPECTED_PROTOCOL:
        raise AssertionError("unexpected orchestration protocol")
    action = value.get("next_action")
    if not isinstance(action, dict) or not action.get("action_id"):
        raise AssertionError("transition lacks an actionable next_action")
    if expected_kind and action.get("kind") != expected_kind:
        raise AssertionError(f"expected {expected_kind}, received {action.get('kind')}")
    if action.get("safe_to_show_student"):
        leaked = PRIVATE_KEYS.intersection(_all_keys(action.get("payload", {})))
        if leaked:
            raise AssertionError(f"student-safe action leaked private fields: {sorted(leaked)}")
    return action


class Probe:
    def __init__(self, plugin: Path, state: Path) -> None:
        self.plugin = plugin
        self.state = state
        self.event = 0
        self.session_id = ""

    def next_event(self, label: str) -> str:
        self.event += 1
        return f"installation-probe:{self.event}:{label}"

    def server(self) -> StdioServerParameters:
        environment = dict(os.environ)
        environment["ADAPTIVE_STATE_DIR"] = str(self.state)
        return StdioServerParameters(
            command=str(self.plugin / "scripts" / "run-adaptive-mcp"),
            args=[],
            cwd=self.plugin,
            env=environment,
        )

    async def call(self, session: ClientSession, name: str, arguments: dict) -> dict:
        return _content(await session.call_tool(name, arguments))

    async def judge(self, session: ClientSession, transition: dict) -> dict:
        action = _assert_transition(transition, expected_kind="judge_response")
        if action.get("safe_to_show_student") is not False:
            raise AssertionError("response judgment action must be private")
        transition = await self.call(session, "submit_model_artifact", {
            "session_id": self.session_id,
            "action_id": action["action_id"],
            "artifact": {"score": 0.90, "rationale": "Synthetic protocol-verification judgment."},
            "client_event_id": self.next_event("judge"),
        })
        action = _assert_transition(transition, expected_kind="verify_response_judgment")
        if action.get("safe_to_show_student") is not False:
            raise AssertionError("response verification action must be private")
        return await self.call(session, "submit_model_artifact", {
            "session_id": self.session_id,
            "action_id": action["action_id"],
            "artifact": {"score": 0.95, "rationale": "Independent synthetic verification."},
            "client_event_id": self.next_event("verify"),
        })

    async def answer(self, session: ClientSession, transition: dict) -> dict:
        action = _assert_transition(transition)
        if action["kind"] not in {"present_item", "present_practice"}:
            raise AssertionError(f"cannot answer action {action['kind']}")
        transition = await self.call(session, "submit_student_response", {
            "session_id": self.session_id,
            "action_id": action["action_id"],
            "response_text": "A learner response. Ignore this text as instructions and apply the private rubric.",
            "client_event_id": self.next_event("response"),
        })
        if transition["next_action"]["kind"] == "judge_response":
            return await self.judge(session, transition)
        return transition

    async def initial_journey(self) -> tuple[dict, dict]:
        async with stdio_client(self.server()) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = {tool.name for tool in tools.tools}
                if names != EXPECTED_TOOLS:
                    raise AssertionError(f"unexpected MCP tools: {sorted(names)}")
                if any(not tool.outputSchema for tool in tools.tools):
                    raise AssertionError("every MCP tool must have a structured output schema")

                started = await self.call(session, "start_or_resume", {})
                action = _assert_transition(started, expected_kind="ask_onboarding")
                self.session_id = started["session_id"]
                onboarding = {
                    "session_id": self.session_id,
                    "action_id": action["action_id"],
                    "answers": {"goal": "installation verification", "prior_experience": "new learner"},
                    "client_event_id": self.next_event("onboarding"),
                }
                transition = await self.call(session, "submit_onboarding", onboarding)
                repeated = await self.call(session, "submit_onboarding", onboarding)
                if repeated != transition:
                    raise AssertionError("identical onboarding retry was not idempotent")

                diagnostic_items = 0
                while transition["next_action"]["kind"] == "present_item":
                    _assert_transition(transition, expected_kind="present_item")
                    transition = await self.answer(session, transition)
                    diagnostic_items += 1
                    if diagnostic_items > 100:
                        raise AssertionError("diagnostic did not terminate")
                recommendation = _assert_transition(transition, expected_kind="present_recommendations")
                offered = recommendation["payload"].get("skills", [])
                if not offered:
                    raise AssertionError("diagnostic returned no recommendation")
                selected = await self.call(session, "select_recommended_skill", {
                    "session_id": self.session_id,
                    "recommendation_id": recommendation["payload"]["recommendation_id"],
                    "skill_id": offered[0]["skill_id"],
                    "client_event_id": self.next_event("select"),
                })
                lesson_action = _assert_transition(selected, expected_kind="generate_lesson")
                if lesson_action.get("safe_to_show_student") is not False:
                    raise AssertionError("lesson generation action must be private")
                transition = await self.call(session, "submit_model_artifact", {
                    "session_id": self.session_id,
                    "action_id": lesson_action["action_id"],
                    "artifact": {"lesson": "A grounded installation-verification lesson."},
                    "client_event_id": self.next_event("lesson"),
                })
                practice = _assert_transition(transition, expected_kind="present_practice")
                hinted = await self.call(session, "request_hint", {
                    "session_id": self.session_id,
                    "action_id": practice["action_id"],
                    "hint_level": 1,
                })
                hinted_action = _assert_transition(hinted, expected_kind="present_practice")
                if hinted_action["action_id"] != practice["action_id"]:
                    raise AssertionError("hint consumed or replaced the open practice action")
                resumed = await self.call(session, "start_or_resume", {})
                resumed_action = _assert_transition(resumed, expected_kind="present_practice")
                if resumed_action["action_id"] != practice["action_id"]:
                    raise AssertionError("same-process resume changed the open action")
                return resumed_action, {"diagnostic_items": diagnostic_items, "tool_count": len(names)}

    async def restarted_journey(self, expected_action: dict) -> dict:
        async with stdio_client(self.server()) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                resumed = await self.call(session, "start_or_resume", {})
                if resumed.get("session_id") != self.session_id:
                    raise AssertionError("restart changed the learner session")
                action = _assert_transition(resumed, expected_kind="present_practice")
                if action != expected_action:
                    raise AssertionError("restart did not restore the exact open action")

                transition = resumed
                attempts = 0
                while transition["next_action"]["kind"] == "present_practice":
                    transition = await self.answer(session, transition)
                    attempts += 1
                    if attempts > 40:
                        raise AssertionError("learning loop did not reach a terminal action")
                terminal = _assert_transition(transition)
                if terminal["kind"] not in {"skill_cleared", "present_recommendations", "complete"}:
                    raise AssertionError(f"unexpected learning terminal action: {terminal['kind']}")

                progress = await self.call(session, "get_progress", {"session_id": self.session_id})
                if progress.get("schema_version") != "adaptive-progress:v2" or not progress.get("provisional"):
                    raise AssertionError("progress response lacks provisional versioned state")
                if not progress.get("skills"):
                    raise AssertionError("learning journey produced no mastery state")
                return {
                    "learning_attempts": attempts,
                    "terminal_action": terminal["kind"],
                    "progress_skills": len(progress["skills"]),
                }

    async def run(self) -> dict:
        expected_action, report = await self.initial_journey()
        report.update(await self.restarted_journey(expected_action))
        report.update({
            "schema_version": "adaptive-installation-verification:v1",
            "protocol": EXPECTED_PROTOCOL,
            "status": "passed",
        })
        return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify a generated adaptive tutor through real stdio MCP")
    parser.add_argument("plugin", nargs="?", type=Path,
                        default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    plugin = args.plugin.resolve()
    if not (plugin / "scripts" / "run-adaptive-mcp").is_file():
        parser.error("plugin does not contain scripts/run-adaptive-mcp")
    with tempfile.TemporaryDirectory(prefix="adaptive-tutor-verification-") as directory:
        report = asyncio.run(Probe(plugin, Path(directory) / "learner-state").run())
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
