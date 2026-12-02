"""Python binding for the Flow runtime.

Thin wrapper over libflowd's C ABI via cffi. Public surface is
``load_ir`` (returns an abstract base class derived from the IR's
tool and model declarations) and ``Runtime`` (runs flows against
a concrete subclass and writes traces). See the README for usage.
"""

from __future__ import annotations

import inspect
import json
import math
import os
import typing
from abc import ABC, abstractmethod

from .redactors import secret_redactor
from .schema import json_schema_for
from .trace import (
    Node,
    Trace,
    TraceDiff,
    diff_traces,
    open_trace,
)

__version__ = "0.1.0"

__all__ = [
    "load_ir",
    "Runtime",
    "Suspension",
    "FlowdError",
    "FlowdRegistrationError",
    "Trace",
    "Node",
    "TraceDiff",
    "open_trace",
    "diff_traces",
    "secret_redactor",
    "json_schema_for",
    "__version__",
]

# The compiled extension (flowd._flowd) static-links libflowd.a. It is
# built by flowd/_cffi_build.py (run `python -m flowd._cffi_build`, or
# `pip install` via cffi_modules). Import is deferred to a helper so an
# unbuilt extension yields a clear message rather than an ImportError at
# package import time.
_ffi = None
_lib = None


def _load_native():
    global _ffi, _lib
    if _lib is not None:
        return
    try:
        from ._flowd import ffi, lib  # type: ignore
    except ImportError as exc:  # pragma: no cover - build-time guidance
        raise FlowdError(
            "the native extension flowd._flowd is not built. Build it with "
            "`python -m flowd._cffi_build` (or `pip install .`), which "
            "static-links flowd/libflowd.a."
        ) from exc
    _ffi, _lib = ffi, lib


# Effect-level string (IR's effect.level) -> FLOWD_EFFECT_* enum value.
_EFFECT_LEVEL = {
    "pure": 0,
    "deterministic": 1,
    "model": 2,
    "mutation": 3,
}


class FlowdError(Exception):
    """A runtime error from libflowd (carries the R-code when known)."""

    def __init__(self, message, code=None):
        super().__init__(message if not code else f"{code}: {message}")
        self.code = code
        self.message = message


class FlowdRegistrationError(FlowdError):
    """flowd_register_tool/model returned a non-zero R15x/150 code."""


_REGISTER_CODES = {
    150: "malformed registration (NULL name/implementation, or a "
         "malformed adapter struct for register_provider)",
    151: "R151 effect-level mismatch with the IR",
    152: "R152 no tool of this name in the IR",
    153: "R153 signature mismatch with the IR",
}


# Python annotation -> Flow primitive. Only these are claimed; any other
# annotation says nothing about the Flow type.
_ANNOTATION_TYPE = {
    str: "string", int: "int", float: "float", bool: "bool",
    "str": "string", "int": "int", "float": "float", "bool": "bool",
}


def _annotation_type(annotation):
    """The Flow type a Python annotation names, or None if it names none."""
    try:
        known = _ANNOTATION_TYPE.get(annotation)
    except TypeError:  # unhashable annotation
        known = None
    if known:
        return known
    if typing.get_origin(annotation) is list:
        args = typing.get_args(annotation)
        inner = _annotation_type(args[0]) if len(args) == 1 else None
        return f"[{inner}]" if inner else None
    return None


def _signature_of(tool, method):
    """What ``method`` accepts and returns, written as a Flow signature.

    The runtime compares it with the IR's declaration of ``tool`` and refuses
    the registration with R153 if they differ. The runtime calls the method
    with one keyword argument per IR parameter, so the signature lists, in the
    IR's order, the IR parameters the method can take by name, then any other
    parameter the method requires. A method that lacks a parameter, or needs
    one the IR never passes, therefore has the wrong number of items. A
    parameter or return annotated ``str``, ``int``, ``float``, ``bool`` or a
    ``list`` of those is declared as that type; anything else is left as the
    IR has it. Returns None when the method cannot be inspected.
    """
    try:
        sig = inspect.signature(method)
    except (TypeError, ValueError):
        return None
    P = inspect.Parameter
    params = list(sig.parameters.values())
    takes_any = any(p.kind is P.VAR_KEYWORD for p in params)
    by_name = {
        p.name: p for p in params if p.kind in (P.POSITIONAL_OR_KEYWORD, P.KEYWORD_ONLY)
    }
    items = []
    for declared in tool.get("input", []):
        p = by_name.pop(declared["name"], None)
        if p is None and not takes_any:
            continue  # the method cannot be given this argument
        claimed = _annotation_type(p.annotation) if p is not None else None
        items.append(f"{declared['name']}: {claimed or declared['type']}")
    for p in params:
        required = p.default is P.empty and p.kind is not P.VAR_POSITIONAL
        if p.kind is P.POSITIONAL_ONLY:
            # The runtime passes arguments by name only, so a required
            # positional-only parameter can never be given one.
            if required:
                items.append(f"{p.name}: ?")
        elif p.name in by_name and required:
            items.append(f"{p.name}: {_annotation_type(p.annotation) or '?'}")
    returns = _annotation_type(sig.return_annotation) or tool["output"]
    return f"({', '.join(items)}) -> {returns}"


def _camel(stem):
    return "".join(part[:1].upper() + part[1:] for part in stem.replace("-", "_").split("_"))


def _check_ir_version(ir):
    version = ir.get("ir_version", "")
    if not isinstance(version, str) or not version.startswith("1."):
        raise FlowdError(
            f"unsupported IR ir_version {version!r}; this binding supports 1.x"
        )


def _read_ir_source(ir):
    """Return the IR JSON text from a path or a JSON string."""
    if isinstance(ir, str) and ir.lstrip().startswith("{"):
        return ir
    with open(ir, "r", encoding="utf-8") as fh:
        return fh.read()


def load_ir(path):
    """Load an IR document and synthesize its abstract base class.

    Returns an ``abc.ABC`` subclass with one ``@abstractmethod`` per
    tool (and per model) declared in the IR; a host subclasses it and
    implements every method. The parsed IR and its raw bytes are
    attached to the class so ``Runtime`` reuses the single parse.
    """
    with open(path, "r", encoding="utf-8") as fh:
        raw = fh.read()
    ir = json.loads(raw)
    _check_ir_version(ir)

    namespace = {}
    for tool in ir.get("tools", []):
        name = tool["name"]

        def _stub(self, *args, _name=name, **kwargs):  # noqa: ANN001
            raise NotImplementedError(_name)

        _stub.__name__ = name
        namespace[name] = abstractmethod(_stub)

    namespace["_flowd_ir"] = ir
    namespace["_flowd_ir_json"] = raw

    stem = os.path.basename(path)
    for suffix in (".ir.json", ".json", ".ir"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    cls_name = _camel(stem) or "Flow"
    return type(cls_name, (ABC,), namespace)


def _find_ir(impl):
    for klass in type(impl).__mro__:
        if "_flowd_ir" in klass.__dict__:
            return klass.__dict__["_flowd_ir"], klass.__dict__["_flowd_ir_json"]
    raise FlowdError(
        "implementation is not a subclass of a load_ir() class "
        "(no IR attached)"
    )


class Suspension:
    """A suspended execution: carries the token and resumes via its Runtime.

    ``token`` is an opaque id, not a path. Store it and hand it back as it
    is. A Runtime on the same IR and ``trace_dir`` can resume it, in this
    process or another, once.
    """

    def __init__(self, token, runtime):
        self.token = token
        self._runtime = runtime

    def resume(self, decision):
        """Resume with ``decision`` (must match the suspended tool's output type)."""
        return self._runtime.resume(self.token, decision)

    def __repr__(self):
        return f"Suspension(token={self.token!r})"


class Runtime:
    """Runs flows against a concrete implementation and writes traces.

    Owns exactly one ``flowd_runtime`` handle (built once from the IR
    that ``load_ir`` already parsed). libflowd is non-reentrant per
    handle, so ``run``/``run_named``/``resume`` must not overlap on one
    Runtime; use the context-manager form or ``close()`` to release the
    handle deterministically.
    """

    def __init__(self, impl, trace_dir="traces", impl_version=None, *, _ir_source=None):
        _load_native()
        self._impl = impl
        if impl is not None:
            self._ir, raw = _find_ir(impl)
        else:
            raw = _ir_source
            self._ir = json.loads(raw)
            _check_ir_version(self._ir)
        self._trace_dir = trace_dir
        self._impl_version = impl_version or getattr(impl, "impl_version", None)
        self._keepalive = []  # ffi.callback cdata must outlive the handle
        self._closed = False

        self._rt = _lib.flowd_load_ir(raw.encode("utf-8"))
        if self._rt == _ffi.NULL:
            raise self._last_error("flowd_load_ir failed")
        # The runtime resolves suspension tokens under this directory, so a
        # fresh Runtime can resume a run another process suspended.
        _lib.flowd_set_trace_dir(self._rt, str(trace_dir).encode("utf-8"))
        try:
            if impl is not None:
                self._register_all()
        except Exception:
            self.close()
            raise

    @classmethod
    def open(cls, ir, *, trace_dir="traces"):
        """Open a tool-less runtime for replay and inspection — registers no
        tool implementations. ``ir`` is a path to an ``.ir.json`` file or the
        IR JSON itself. Use the normal constructor when you need to run flows.
        """
        return cls(None, trace_dir=trace_dir, _ir_source=_read_ir_source(ir))

    # -- registration -------------------------------------------------

    def _register_all(self):
        for tool in self._ir.get("tools", []):
            name = tool["name"]
            level = tool["effect"]["level"]
            method = getattr(self._impl, name, None)
            if not callable(method):
                raise FlowdRegistrationError(
                    f"tool '{name}' is declared in the IR but the "
                    f"implementation's '{name}' attribute is missing or not "
                    f"callable"
                )

            cb = _ffi.callback("flowd_tool_fn", self._make_callback(method))
            self._keepalive.append(cb)

            # Declare what the method accepts and returns. The runtime
            # checks it against the IR and answers R153 on a mismatch, so a
            # method with the wrong parameters fails here, not mid-run.
            declared = _signature_of(tool, method)
            sig = declared.encode("utf-8") if declared else _ffi.NULL
            ver = (
                self._impl_version.encode("utf-8")
                if self._impl_version
                else _ffi.NULL
            )

            if level == "model":
                rc = _lib.flowd_register_model(
                    self._rt, name.encode("utf-8"), sig, cb, ver, _ffi.NULL
                )
            else:
                # An IR with an unrecognized effect level would otherwise
                # raise a bare KeyError here; surface it as the binding's
                # own registration error instead.
                code = _EFFECT_LEVEL.get(level)
                if code is None:
                    raise FlowdRegistrationError(
                        f"tool {name!r} has unknown effect level {level!r}"
                    )
                rc = _lib.flowd_register_tool(
                    self._rt, name.encode("utf-8"), code, sig,
                    cb, ver, _ffi.NULL,
                )
            if rc != 0:
                detail = _REGISTER_CODES.get(rc, f"code {rc}")
                if rc == 153:
                    # The runtime leaves a message with both signatures.
                    detail = f"{detail}: {self._last_error('').message}"
                raise FlowdRegistrationError(
                    f"registering '{name}': {detail}", code=str(rc)
                )

    def _make_callback(self, method):
        def _cb(args_json, err_ptr, _user_ctx):
            try:
                args = json.loads(_ffi.string(args_json).decode("utf-8"))
                result = method(**args)
                out = json.dumps(result).encode("utf-8")
                # Return through the runtime's own allocator: libflowd free()s
                # this pointer, so a cffi-owned buffer (e.g. ffi.new) here would
                # be a cross-allocator free. flowd_py_strdup malloc()s into the
                # runtime's heap on purpose.
                return _lib.flowd_py_strdup(out)
            except Exception as exc:  # never let an exception cross into C
                err = json.dumps(
                    {
                        "severity": "error",
                        "id": "R155",
                        "message": f"{type(exc).__name__}: {exc}",
                    }
                ).encode("utf-8")
                err_ptr[0] = _lib.flowd_py_strdup(err)
                return _ffi.NULL

        return _cb

    # -- secrets ------------------------------------------------------

    def set_redactor(self, redactor):
        """Install a byte-rewrite redactor (layer 3 of the secrets pattern).

        ``redactor(data: bytes) -> bytes | None`` runs on every value the
        trace writer persists; return new bytes to rewrite, or ``None`` to
        leave them untouched. ``redactor=None`` clears any prior redactor.
        """
        self._check_open()
        if redactor is None:
            _lib.flowd_set_redactor(self._rt, _ffi.NULL, _ffi.NULL)
            return

        def _cb(data, length, out_len, _user_ctx):
            try:
                original = _ffi.buffer(data, length)[:]
                new = redactor(original)
                if new is None:
                    return _ffi.NULL
                buf = bytes(new)
                out_len[0] = len(buf)
                return _lib.flowd_py_memdup(buf, len(buf))
            except Exception:
                return _ffi.NULL  # on failure, leave bytes untouched

        cb = _ffi.callback("flowd_redactor_fn", _cb)
        self._keepalive.append(cb)
        _lib.flowd_set_redactor(self._rt, cb, _ffi.NULL)

    # -- budget -------------------------------------------------------

    def set_budget(self, *, tokens=None, cost_cents=None, elapsed_ms=None):
        """Limit what each run on this Runtime may spend on model calls.

        ``tokens`` caps tokens_in plus tokens_out, ``cost_cents`` the cost, and
        ``elapsed_ms`` the time spent in model calls, each summed over one run,
        resume or replay. ``None`` or 0 means no limit. When a model call
        pushes a total past its limit, the run stops at that call and raises
        ``FlowdError`` with code ``R161``; no later step runs and try/else
        does not catch it. The trace keeps that call's usage.

        Tokens and cost are counted from providers that report them
        (``register_provider`` with ``invoke_with_metrics``); time is measured
        for every provider call. A model method on the implementation class
        counts toward none of them. Calling this again replaces the limits;
        with no arguments it removes them.
        """
        self._check_open()
        for name, value in (("tokens", tokens), ("elapsed_ms", elapsed_ms)):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"{name} must be a non-negative whole number")
        if cost_cents is not None and (
            isinstance(cost_cents, bool) or not math.isfinite(cost_cents) or cost_cents < 0
        ):
            raise ValueError("cost_cents must be a finite, non-negative number")
        _lib.flowd_set_budget(
            self._rt, int(tokens or 0), float(cost_cents or 0.0), int(elapsed_ms or 0)
        )

    # -- providers ----------------------------------------------------

    def register_provider(self, adapter):
        """Register a model provider adapter (the gateway's preferred path).

        ``adapter`` supplies:
          - ``name``: a provider id string (e.g. ``"openai"``);
          - ``supports_model(model_id) -> bool``;
          - ``invoke(model_id, request_json: str) -> response`` (a JSON
            string or a JSON-serializable value).

        Adapters are tried in registration order; the first whose
        ``supports_model`` returns true serves each model call, taking
        precedence over any per-model method.
        """
        self._check_open()

        pname = getattr(adapter, "name", None)
        if not pname:
            raise FlowdError("provider adapter needs a 'name'")
        name_buf = _ffi.new("char[]", str(pname).encode("utf-8"))

        def _provider_name():
            return name_buf

        def _supports(model_id, _ctx):
            try:
                return 1 if adapter.supports_model(
                    _ffi.string(model_id).decode("utf-8")
                ) else 0
            except Exception:
                return 0

        def _invoke(model_id, request_json, err_msg, _ctx):
            try:
                resp = adapter.invoke(
                    _ffi.string(model_id).decode("utf-8"),
                    _ffi.string(request_json).decode("utf-8"),
                )
                if not isinstance(resp, (str, bytes)):
                    resp = json.dumps(resp)
                out = resp.encode("utf-8") if isinstance(resp, str) else resp
                return _lib.flowd_py_strdup(out)
            except Exception as exc:
                err_msg[0] = _lib.flowd_py_strdup(
                    f"{type(exc).__name__}: {exc}".encode("utf-8")
                )
                return _ffi.NULL

        cb_name = _ffi.callback("flowd_provider_name_fn", _provider_name)
        cb_supports = _ffi.callback("flowd_provider_supports_fn", _supports)
        cb_invoke = _ffi.callback("flowd_provider_invoke_fn", _invoke)

        struct = _ffi.new("flowd_provider_adapter_t *")
        struct.provider_name = cb_name
        struct.supports_model = cb_supports
        struct.invoke = cb_invoke
        struct.user_ctx = _ffi.NULL
        struct.invoke_with_metrics = _ffi.NULL

        keep = [cb_name, cb_supports, cb_invoke, name_buf, struct]

        # Optional v2 path: an adapter that also reports token/cost metrics via
        # ``invoke_with_metrics(model_id, request_json) -> {"response", "tokens_in",
        # "tokens_out", "cost_cents"}``. The gateway prefers it when set and rolls
        # the reported usage into the run's budget and the trace's model_call nodes.
        metrics_fn = getattr(adapter, "invoke_with_metrics", None)
        if callable(metrics_fn):
            def _metrics(model_id, request_json, result, _ctx):
                try:
                    m = metrics_fn(
                        _ffi.string(model_id).decode("utf-8"),
                        _ffi.string(request_json).decode("utf-8"),
                    )
                    resp = m["response"]
                    if not isinstance(resp, (str, bytes)):
                        resp = json.dumps(resp)
                    out = resp.encode("utf-8") if isinstance(resp, str) else resp
                    result.response_json = _lib.flowd_py_strdup(out)
                    result.err_msg = _ffi.NULL
                    result.tokens_in = int(m.get("tokens_in", 0))
                    result.tokens_out = int(m.get("tokens_out", 0))
                    result.cost_cents = float(m.get("cost_cents", 0.0))
                except Exception as exc:
                    result.response_json = _ffi.NULL
                    result.err_msg = _lib.flowd_py_strdup(
                        f"{type(exc).__name__}: {exc}".encode("utf-8")
                    )

            cb_metrics = _ffi.callback("flowd_provider_metrics_fn", _metrics)
            struct.invoke_with_metrics = cb_metrics
            keep.append(cb_metrics)

        # struct + callbacks + name buffer must outlive the runtime.
        self._keepalive.extend(keep)

        rc = _lib.flowd_register_provider(self._rt, struct)
        if rc != 0:
            raise FlowdRegistrationError(
                f"register_provider: {_REGISTER_CODES.get(rc, f'code {rc}')}",
                code=str(rc),
            )

    # -- execution ----------------------------------------------------

    def run(self, input, flow=None):
        """Run a flow. Returns its output, a ``Suspension``, or raises.

        ``flow`` selects a named flow in a multi-flow IR (via
        ``flowd_run_named``); omit it to run the IR's first flow.
        """
        self._check_open()
        susp = _ffi.new("char **")
        input_json = json.dumps(input).encode("utf-8")
        trace_dir = self._trace_dir.encode("utf-8")
        if flow is None:
            out = _lib.flowd_run(self._rt, input_json, trace_dir, susp)
        else:
            out = _lib.flowd_run_named(
                self._rt, flow.encode("utf-8"), input_json, trace_dir, susp
            )
        return self._finish(out, susp)

    def resume(self, token, decision):
        """Resume a suspended flow. Writes a new trace; original is untouched.

        The runtime looks ``token`` up under this Runtime's ``trace_dir`` and
        never opens it as a path. A token resumes once: when the resume
        completes or suspends again, a second resume raises ``FlowdError``
        with code ``R159``. So does one after a resume that failed once a step
        past the gate had started. A resume that fails before that (a decision
        of the wrong type) leaves the token usable.
        """
        self._check_open()
        susp = _ffi.new("char **")
        out = _lib.flowd_resume(
            self._rt,
            token.encode("utf-8"),
            json.dumps(decision).encode("utf-8"),
            susp,
        )
        return self._finish(out, susp)

    def replay(self, original_trace_dir, new_trace_dir, *, model=None, flow=None):
        """Re-execute a recorded trace, writing a new one, and return its output.

        ``model=None`` restores every node from the original trace (verifies
        determinism; a mutation is never re-invoked). A model id re-invokes
        only the model nodes via the gateway against that model with the
        recorded inputs — register a provider that serves it first. ``flow``
        selects the flow (defaults to the IR's sole flow). Pair with
        ``diff_traces(original_trace_dir, new_trace_dir)`` to see what changed.
        """
        self._check_open()
        out = _lib.flowd_replay(
            self._rt,
            (flow or self._sole_flow()).encode("utf-8"),
            str(original_trace_dir).encode("utf-8"),
            str(new_trace_dir).encode("utf-8"),
            model.encode("utf-8") if model else _ffi.NULL,
        )
        if out == _ffi.NULL:
            raise self._last_error("replay failed")
        value = _ffi.string(out).decode("utf-8")
        _lib.free(out)
        return json.loads(value)

    @property
    def last_execution_id(self):
        """The execution id of the record the most recent ``run``, ``resume``
        or ``replay`` wrote, or ``None`` if that call wrote no trace.

        The record is ``<trace_dir>/<flow>/<execution_id>``. A suspended or
        failed run reports its record too; a resume reports the new one. A
        call this binding refuses before it reaches the runtime, such as
        ``replay`` without ``flow`` on a runtime with several flows, leaves
        the value unchanged.
        """
        self._check_open()
        out = _lib.flowd_last_execution_id(self._rt)
        if out == _ffi.NULL:
            return None
        value = _ffi.string(out).decode("utf-8")
        _lib.free(out)
        return value

    def _sole_flow(self):
        flows = self._ir.get("flows", [])
        if len(flows) == 1:
            return flows[0]["name"]
        raise FlowdError(
            "the IR declares multiple flows; pass flow=<name> to replay()"
        )

    def _finish(self, out, susp):
        # flowd_run/resume return NULL for BOTH completion-failure and
        # suspension; the suspension-token out-param disambiguates.
        if out != _ffi.NULL:
            value = _ffi.string(out).decode("utf-8")
            _lib.free(out)
            return json.loads(value)
        if susp[0] != _ffi.NULL:
            token = _ffi.string(susp[0]).decode("utf-8")
            _lib.free(susp[0])
            return Suspension(token, self)
        raise self._last_error("flow execution failed")

    # -- lifecycle ----------------------------------------------------

    def _last_error(self, fallback):
        err = _lib.flowd_last_error_json(self._rt) if self._rt else _ffi.NULL
        if err == _ffi.NULL:
            return FlowdError(fallback)
        text = _ffi.string(err).decode("utf-8")
        _lib.free(err)
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            return FlowdError(text)
        return FlowdError(obj.get("message", text), code=obj.get("id"))

    def _check_open(self):
        if self._closed:
            raise FlowdError("Runtime is closed")

    def close(self):
        if not self._closed and getattr(self, "_rt", None) not in (None, _ffi.NULL):
            _lib.flowd_destroy(self._rt)
        self._rt = None
        self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
