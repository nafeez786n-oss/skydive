"""Tests for M19 Ollama discovery (mock loopback HTTP server), model-backed planning, and adaptive replanning."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from freefall.core.contracts import Milestone, Objective, ProjectPlan, RiskTier, TaskNode, TaskStatus
from freefall.planner import OllamaPlannerBackend, PlannerError, ProjectPlanner, replan_project
from freefall.projects import ProjectStore
from freefall.routing import ModelRegistry, ModelRouter, discover_ollama_models


@pytest.fixture()
def fake_ollama():
    plan_json = json.dumps(
        {
            "milestones": [{"id": "m1", "title": "Build", "task_ids": ["t1"]}],
            "tasks": [
                {
                    "id": "t1",
                    "title": "Implement API",
                    "milestone_id": "m1",
                    "owner_agent": "coder",
                    "acceptance_criteria": ["tests pass"],
                    "risk_tier": "low",
                    "requires_approval": False,
                }
            ],
            "rationale": "Single focused milestone",
            "assumptions": ["Python 3.12 installed"],
            "confidence": 0.85,
        }
    )

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/api/tags":
                body = json.dumps(
                    {
                        "models": [
                            {"name": "qwen3-vl:8b", "size": 5_000_000_000},
                            {"name": "qwen2.5-coder:7b", "size": 4_200_000_000},
                        ]
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            if self.path == "/api/chat":
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                body = json.dumps({"message": {"content": plan_json}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_m19_ollama_discovery_and_model_planner_fixture(fake_ollama: str) -> None:
    reg = ModelRegistry()
    router = ModelRouter(reg)
    found = discover_ollama_models(fake_ollama, registry=reg, router=router)
    assert len(found) == 2
    assert reg.get("ollama:qwen3-vl:8b") is not None
    assert reg.get("ollama:qwen3-vl:8b").vision is True  # type: ignore[union-attr]
    assert reg.get("ollama:qwen2.5-coder:7b").coding is True  # type: ignore[union-attr]

    backend = OllamaPlannerBackend("qwen2.5-coder:7b", base_url=fake_ollama)
    plan = ProjectPlanner(backend=backend).build_plan("Build a Python API")
    assert plan.estimated_resources["planning_source"] == "model"
    assert plan.decisions[0]["source"] == "model"
    assert plan.tasks[0].title == "Implement API"


def test_m19_ollama_outage_falls_back_explicitly() -> None:
    backend = OllamaPlannerBackend("qwen2.5-coder:7b", base_url="http://127.0.0.1:1", timeout_s=0.5)
    plan = ProjectPlanner(backend=backend).build_plan("Build a Python API")
    assert plan.estimated_resources.get("planning_source") != "model"
    assert len(plan.tasks) >= 1


def test_m19_adaptive_replan_preserves_completed_tasks() -> None:
    with ProjectStore() as store:
        store.save_plan(
            ProjectPlan(
                project_id="rp",
                objective=Objective(id="o1", goal="Replan demo"),
                milestones=[Milestone(id="m1", title="M1", task_ids=["t1", "t2"])],
                tasks=[
                    TaskNode(
                        id="t1",
                        title="Done work",
                        milestone_id="m1",
                        status=TaskStatus.DONE,
                        acceptance_criteria=["ok"],
                    ),
                    TaskNode(
                        id="t2",
                        title="Old failed step",
                        milestone_id="m1",
                        depends_on=["t1"],
                        status=TaskStatus.FAILED,
                        acceptance_criteria=["ok"],
                    ),
                ],
            )
        )
        with pytest.raises(PlannerError, match="cannot overwrite completed task"):
            replan_project(
                store,
                "rp",
                reason="bad",
                new_tasks=[TaskNode(id="t1", title="Overwrite", milestone_id="m1", acceptance_criteria=["ok"])],
            )

        revised = replan_project(
            store,
            "rp",
            reason="Switched approach after timeout",
            new_tasks=[
                TaskNode(
                    id="t3",
                    title="New safe step",
                    milestone_id="m1",
                    depends_on=["t1"],
                    risk_tier=RiskTier.LOW,
                    acceptance_criteria=["verified"],
                )
            ],
        )
        assert [t.id for t in revised.tasks] == ["t1", "t3"]
        assert revised.tasks[0].status == TaskStatus.DONE
