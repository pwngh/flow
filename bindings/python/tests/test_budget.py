"""Run budgets: a model call that goes past a limit stops the run."""

import glob

import pytest

from flowd import FlowdError, Runtime, load_ir, open_trace


class Metered:
    """A provider that reports 10 tokens in, 10 out and 1.5 cents a call."""

    name = "metered"

    def supports_model(self, model_id):
        return model_id == "m1"

    def invoke(self, model_id, request_json):
        return '"yes"'  # a JSON string

    def invoke_with_metrics(self, model_id, request_json):
        return {"response": '"yes"', "tokens_in": 10, "tokens_out": 10, "cost_cents": 1.5}


def spend(tmp_path, ir, **limits):
    Spend = load_ir(ir("spend"))
    notified = []

    class Impl(Spend):
        def ask(self, q):
            raise AssertionError("the provider answers, not this method")

        def notify(self, what):
            notified.append(what)
            return True

    rt = Runtime(Impl(), trace_dir=str(tmp_path))
    rt.register_provider(Metered())
    if limits:
        rt.set_budget(**limits)
    return rt, notified


def test_the_call_that_goes_past_the_token_limit_stops_the_run(tmp_path, ir):
    rt, notified = spend(tmp_path, ir, tokens=15)
    with rt:
        with pytest.raises(FlowdError) as exc:
            rt.run("hi")
        record = tmp_path / "spend" / rt.last_execution_id
    assert exc.value.code == "R161"
    assert "20 tokens used, limit 15" in str(exc.value)
    assert notified == []  # the mutation after the model call did not run
    t = open_trace(str(record))
    assert t.status == "failed"
    assert t.budget["tokens_in"] == 10 and t.budget["tokens_out"] == 10


def test_the_cost_limit_stops_the_run(tmp_path, ir):
    rt, notified = spend(tmp_path, ir, cost_cents=1.0)
    with rt, pytest.raises(FlowdError) as exc:
        rt.run("hi")
    assert exc.value.code == "R161" and "cost_cents" in str(exc.value)
    assert notified == []


def test_a_run_within_budget_completes(tmp_path, ir):
    rt, notified = spend(tmp_path, ir, tokens=20, cost_cents=1.5)
    with rt:
        assert rt.run("hi") is True
    assert notified == ["yes"]


def test_no_arguments_removes_the_limits(tmp_path, ir):
    rt, notified = spend(tmp_path, ir, tokens=1)
    with rt:
        rt.set_budget()
        assert rt.run("hi") is True
    assert notified == ["yes"]


def test_a_negative_limit_is_refused(tmp_path, ir):
    rt, _ = spend(tmp_path, ir)
    with rt, pytest.raises(ValueError):
        rt.set_budget(tokens=-1)


@pytest.mark.parametrize("limits", [
    {"tokens": 0.5},                    # would truncate to 0, no limit
    {"elapsed_ms": 2.5},
    {"cost_cents": float("nan")},
    {"cost_cents": float("inf")},
])
def test_a_limit_that_would_not_cap_anything_is_refused(tmp_path, ir, limits):
    rt, _ = spend(tmp_path, ir)
    with rt, pytest.raises(ValueError):
        rt.set_budget(**limits)
    assert not glob.glob(str(tmp_path / "spend" / "*"))


def test_a_failed_call_past_the_time_limit_is_not_caught_by_try_else(tmp_path, ir):
    import time

    class SlowFailure:
        """A provider that takes 50 ms, then fails without retrying."""

        name = "slow"

        def supports_model(self, model_id):
            return model_id == "m1"

        def invoke(self, model_id, request_json):
            time.sleep(0.05)
            raise RuntimeError("noretry: the model is down")

    Spend = load_ir(ir("spend_else"))
    notified = []

    class Impl(Spend):
        def ask(self, q):
            raise AssertionError("the provider answers, not this method")

        def notify(self, what):
            notified.append(what)
            return True

    with Runtime(Impl(), trace_dir=str(tmp_path)) as rt:
        rt.register_provider(SlowFailure())
        rt.set_budget(elapsed_ms=10)
        with pytest.raises(FlowdError) as exc:
            rt.run("hi")
    assert exc.value.code == "R161" and "elapsed_ms" in str(exc.value)
    assert notified == []  # the else arm and the mutation after it did not run
