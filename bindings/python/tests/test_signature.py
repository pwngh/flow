"""Tool signatures: the binding declares what each method takes and returns,
and the runtime refuses a registration that disagrees with the IR (R153)."""

from pathlib import Path

import pytest

from flowd import FlowdRegistrationError, Runtime, load_ir
from flowd import _signature_of
from flowd.serve import MemoryStore, idempotent


def _ir(name):
    return str(Path(__file__).parent / "fixtures" / f"{name}.ir.json")


# tool credit_check(id: string) -> int
# tool record_decision(id: string, approved: bool) -> bool
Onboard = load_ir(_ir("onboard"))
CREDIT = {"name": "credit_check", "input": [{"name": "id", "type": "string"}], "output": "int"}
RECORD = {
    "name": "record_decision",
    "input": [{"name": "id", "type": "string"}, {"name": "approved", "type": "bool"}],
    "output": "bool",
}


def host(credit_check, record_decision=None):
    def record(self, id, approved):
        return True

    return type(
        "Impl",
        (Onboard,),
        {"credit_check": credit_check, "record_decision": record_decision or record},
    )()


def rejected(tmp_path, credit_check, record_decision=None):
    with pytest.raises(FlowdRegistrationError) as exc:
        Runtime(host(credit_check, record_decision), trace_dir=str(tmp_path))
    assert exc.value.code == "153"
    return str(exc.value)


def test_a_method_with_the_irs_parameters_registers_and_runs(tmp_path):
    def credit_check(self, id: str) -> int:
        return 750

    def record_decision(self, id: str, approved: bool) -> bool:
        return True

    with Runtime(host(credit_check, record_decision), trace_dir=str(tmp_path)) as rt:
        assert rt.run({"id": "ok", "amount": 1}) == {"approved": True, "score": 750}


def test_a_misnamed_parameter_fails_at_registration(tmp_path):
    def credit_check(self, customer_id):
        return 750

    message = rejected(tmp_path, credit_check)
    assert "credit_check" in message
    assert "(customer_id: ?) -> int" in message      # what the method takes
    assert "(id: string) -> int" in message          # what the IR declares


def test_a_missing_parameter_fails_at_registration(tmp_path):
    def record_decision(self, id):
        return True

    message = rejected(tmp_path, lambda self, id: 1, record_decision)
    assert "(id: string) -> bool" in message
    assert "(id: string, approved: bool) -> bool" in message


def test_an_extra_required_parameter_fails_at_registration(tmp_path):
    def credit_check(self, id, bureau):
        return 750

    assert "(id: string, bureau: ?) -> int" in rejected(tmp_path, credit_check)


def test_an_annotation_that_contradicts_the_ir_fails_at_registration(tmp_path):
    def takes_int(self, id: int):
        return 750

    def returns_str(self, id) -> str:
        return "750"

    assert "(id: int) -> int" in rejected(tmp_path, takes_int)
    assert "(id: string) -> string" in rejected(tmp_path, returns_str)


def test_parameters_the_ir_does_not_pass_are_fine_when_optional(tmp_path):
    def with_default(self, id, bureau="main"):
        return 750

    def with_kwargs(self, **inputs):
        return 750

    def keyword_only(self, *, id):
        return 750

    for method in (with_default, with_kwargs, keyword_only):
        with Runtime(host(method), trace_dir=str(tmp_path)) as rt:
            assert rt.run({"id": "ok", "amount": 1})["score"] == 750


def test_a_positional_only_parameter_fails_at_registration(tmp_path):
    # The runtime passes arguments by name, so `id` here can never be given.
    def credit_check(self, id: str, /) -> int:
        return 750

    assert "(id: ?) -> int" in rejected(tmp_path, credit_check)


def test_a_defaulted_positional_only_parameter_is_fine(tmp_path):
    def credit_check(self, bureau="main", /, *, id):
        return 750

    with Runtime(host(credit_check), trace_dir=str(tmp_path)) as rt:
        assert rt.run({"id": "ok", "amount": 1})["score"] == 750


def test_a_wrapped_method_is_checked_by_its_own_parameters(tmp_path):
    store = MemoryStore()

    @idempotent(store)
    def record_decision(self, id, approved):
        return True

    with Runtime(host(lambda self, id: 750, record_decision), trace_dir=str(tmp_path)) as rt:
        assert rt.run({"id": "ok", "amount": 1})["approved"] is True

    @idempotent(store)
    def wrong(self, id):
        return True

    assert "(id: string) -> bool" in rejected(tmp_path, lambda self, id: 1, wrong)


@pytest.mark.parametrize(
    "method,expected",
    [
        (lambda id, approved: True, "(id: string, approved: bool) -> bool"),
        (lambda approved, id: True, "(id: string, approved: bool) -> bool"),  # IR order
        (lambda id: True, "(id: string) -> bool"),
        (lambda id, approved, why: True, "(id: string, approved: bool, why: ?) -> bool"),
        (lambda id, approved, why=None: True, "(id: string, approved: bool) -> bool"),
        (lambda **kw: True, "(id: string, approved: bool) -> bool"),
        (lambda *args: True, "() -> bool"),
        (len, None),  # a builtin with no Python signature for these names
    ],
)
def test_signature_of(method, expected):
    if expected is None:
        assert _signature_of(RECORD, method) in (None, "(obj: ?) -> bool")
    else:
        assert _signature_of(RECORD, method) == expected


def test_signature_of_reads_simple_annotations_only():
    def typed(id: str, approved: bool) -> bool:
        return True

    def listed(id: "str", approved: list[int]) -> list[str]:
        return []

    def opaque(id: object, approved: "Decision") -> dict:  # noqa: F821
        return {}

    assert _signature_of(RECORD, typed) == "(id: string, approved: bool) -> bool"
    assert _signature_of(RECORD, listed) == "(id: string, approved: [int]) -> [string]"
    assert _signature_of(RECORD, opaque) == "(id: string, approved: bool) -> bool"
