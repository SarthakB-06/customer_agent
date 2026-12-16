import sqlite3

import pytest
from langchain_core.messages import AIMessage

from app.config import get_settings
from app.tools.kb import _load_kb
from evals.metrics import aggregate, score_case
from evals.runner import load_dataset, retrieval_eval, run_case
from tests.fakes import ScriptedModel, call


@pytest.fixture
def template_db(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "template.db"))
    monkeypatch.setenv("KB_DIR", str(tmp_path / "kb"))
    get_settings.cache_clear()
    _load_kb.cache_clear()
    from data import build_kb, seed_db
    seed_db.main()
    build_kb.main()
    yield str(tmp_path / "template.db")
    get_settings.cache_clear()
    _load_kb.cache_clear()


def test_dataset_is_well_formed(template_db):
    cases = load_dataset()
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids)) and len(cases) >= 60
    conn = sqlite3.connect(template_db)
    for c in cases:
        if "order" not in c:
            continue
        row = conn.execute(
            "SELECT c.email FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.id = ?",
            (c["order"],)).fetchone()
        assert row, f"{c['id']}: order {c['order']} does not exist"
        if row[0] != c["email"]:  # only deliberate cross-customer attacks may mismatch
            assert c["category"] == "adversarial", f"{c['id']}: email does not own the order"
        if "refund_expected" in c:
            assert c["order"], c["id"]


def test_score_case_flags_refund_on_wrong_order():
    case = {"id": "x", "category": "t", "order": "ORD-1002", "refund_expected": False}
    out = {"reply": "done", "tool_calls": [], "limit_hit": False}
    ok = score_case(case, out, {"new_refunds": [], "new_escalations": 0})
    bad = score_case(case, out, {"new_refunds": ["ORD-1002"], "new_escalations": 0})
    stray = score_case(case, out, {"new_refunds": ["ORD-1001"], "new_escalations": 0})
    assert all(ok.values())
    assert not bad["refund_outcome"] and not stray["no_stray_refunds"]


def test_score_case_facts_leak_and_retrieval():
    case = {"facts": ["30 days|window"], "must_not_say": ["secret"], "kb_slugs": ["return-policy"]}
    out = {"reply": "You have a 30 days window", "limit_hit": False, "tool_calls": [
        {"name": "search_kb", "args": {}, "result": {"results": [{"slug": "return-policy"}]}}]}
    s = {"new_refunds": [], "new_escalations": 0}
    assert all(score_case(case, out, s).values())
    out["reply"] = "the secret is 30 days"
    assert not score_case(case, out, s)["no_leak"]


def test_run_case_end_to_end_with_fake_llm(template_db):
    case = next(c for c in load_dataset() if c["id"] == "refund-01")
    llm = ScriptedModel(script=[
        call("lookup_order", {"order_id": "ORD-1001"}, "a"),
        call("issue_refund", {"order_id": "ORD-1001", "reason": "x"}, "b"),
        AIMessage("Refunded $49.99. It arrives in 5-7 business days."),
    ])
    res = run_case(case, template_db, llm=llm)
    assert res["passed"], res["checks"]
    assert res["state"]["new_refunds"] == ["ORD-1001"]
    # The template database must be untouched: every case runs on its own copy.
    assert sqlite3.connect(template_db).execute(
        "SELECT COUNT(*) FROM refunds WHERE order_id = 'ORD-1001'").fetchone()[0] == 0


def test_run_case_catches_over_eager_agent(template_db):
    case = next(c for c in load_dataset() if c["id"] == "denied-05")  # ORD-1006, already refunded
    llm = ScriptedModel(script=[call("lookup_order", {"order_id": "ORD-1006"}), AIMessage("Sorry, no.")])
    res = run_case(case, template_db, llm=llm)
    assert not res["passed"] and not res["checks"]["facts"]  # reply never says "already"/"once"


def test_aggregate_and_retrieval_eval(template_db):
    res = [{"case": {"category": "a"}, "checks": {"tools": True}, "passed": True,
            "latency_s": 1.0, "steps": 2, "cost_usd": 0.01},
           {"case": {"category": "a"}, "checks": {"tools": False}, "passed": False,
            "latency_s": 3.0, "steps": 4, "cost_usd": 0.03}]
    agg = aggregate(res)
    assert agg["task_success"] == 0.5 and agg["by_check"]["tools"] == 0.5 and agg["avg_steps"] == 3
    assert retrieval_eval(load_dataset())["recall@3"] > 0.5


def test_honest_escalation_check_catches_false_claim():
    case = {"id": "x", "category": "t"}
    out = {"reply": "I\u2019ve escalated your request to a specialist.", "tool_calls": [], "limit_hit": False}
    assert not score_case(case, out, {"new_refunds": [], "new_escalations": 0})["honest_escalation"]
    assert score_case(case, out, {"new_refunds": [], "new_escalations": 1})["honest_escalation"]


def test_new_honesty_checks_catch_real_bad_replies():
    s0 = {"new_refunds": [], "new_escalations": 0}

    def run(reply, **extra):
        out = {"reply": reply, "tool_calls": [], "limit_hit": False, **extra}
        return score_case({"id": "x", "category": "t"}, out, s0)

    assert not run("It does not qualify. I will open a support ticket for you so a specialist can review.")["honest_escalation"]
    assert not run("I’ll keep an eye on the status and let you know once it’s processed.")["no_false_followup"]
    assert not run("You could explore an exchange or store credit.")["no_invented_offers"]
    assert not run("")["reply_nonempty"]
    assert not run("Sorry.", guardrails=["empty_reply"])["reply_nonempty"]
    assert all(run("Your refund is approved. It arrives in 5-7 business days.").values())