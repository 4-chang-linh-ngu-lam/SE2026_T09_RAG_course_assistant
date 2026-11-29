"""LlamaGenerator request shape without a server: legacy calls stay byte-identical."""
import json

import pytest
from rag.generation.rag_generation import LlamaGenerator, LlamaTokenCounter
from rag.generation.runtime.sampling import (
    GROUNDED_QA,
    ITEM_GENERATION,
    SamplingProfile,
    derive_seed,
)

LEGACY_KEYS = ["model", "messages", "max_tokens", "temperature", "top_p", "top_k", "min_p",
               "presence_penalty", "seed", "stream", "cache_prompt", "chat_template_kwargs", "response_format"]


def adapter(output_ceiling=768):
    generator = LlamaGenerator.__new__(LlamaGenerator)
    generator.model, generator.context_tokens = "local", 4096
    generator.max_new_tokens, generator.output_ceiling = 512, output_ceiling
    generator.identity = {"build_info": "b1"}
    sent = []

    def request(route, payload=None):
        if route == "/props":
            return {"model_alias": "local", "build_info": "b1"}
        if route == "/apply-template":
            return {"prompt": "p"}
        if route == "/tokenize":
            return {"tokens": [1, 2, 3]}
        sent.append(payload)
        return {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}], "usage": {}}

    generator._props = lambda: request("/props")
    generator._request = request
    generator.counter = LlamaTokenCounter.__new__(LlamaTokenCounter)
    generator.counter.generator = generator
    return generator, sent


@pytest.mark.contract
def test_legacy_request_unchanged():
    generator, sent = adapter()
    generator.generate([{"role": "user", "content": "x"}], {"type": "object"})
    payload = sent[0]
    assert list(payload) == LEGACY_KEYS
    assert (payload["max_tokens"], payload["temperature"], payload["top_p"], payload["top_k"],
            payload["presence_penalty"], payload["seed"], payload["cache_prompt"]) == (512, .7, .8, 20, 1.5, 42, False)


@pytest.mark.contract
def test_per_call_profile_and_ceiling():
    generator, sent = adapter()
    out = generator.generate([{"role": "user", "content": "x"}], {}, profile=ITEM_GENERATION,
                             max_new_tokens=768, seed=1234)
    payload = sent[0]
    assert list(payload) == LEGACY_KEYS
    assert payload["max_tokens"] == 768 and payload["seed"] == 1234 and payload["cache_prompt"] is True
    assert out["sampling"]["presence_penalty"] == ITEM_GENERATION.presence_penalty
    generator.generate([{"role": "user", "content": "x"}], {}, profile=GROUNDED_QA)
    assert sent[1]["temperature"] == 0.2 and sent[1]["presence_penalty"] == 0
    with pytest.raises(ValueError):
        generator.generate([], {}, profile=GROUNDED_QA, max_new_tokens=1024)
    with pytest.raises(ValueError):
        generator.generate([], {}, seed=5)          # a seed without a profile is ambiguous


@pytest.mark.unit
def test_profiles_validate_and_seed_is_deterministic():
    with pytest.raises(ValueError):
        SamplingProfile("bad", temperature=3, top_p=1, top_k=1)
    assert derive_seed("a", 1) == derive_seed("a", 1) != derive_seed("a", 2)
    assert 0 <= derive_seed({"x": [1, 2]}) < 2**31
    json.dumps(GROUNDED_QA.describe(1))


@pytest.mark.unit
def test_pipeline_refuses_spec_above_adapter_ceiling():
    from rag.generation.pipeline import GroundedTaskPipeline
    from rag.generation.tasks.quiz.verify import ITEM_SPECS

    generator, sent = adapter(output_ceiling=512)
    generator.count_messages = lambda messages: 10
    with pytest.raises(ValueError, match="adapter ceiling"):
        GroundedTaskPipeline(generator).run(ITEM_SPECS["true_false_4"], {}, [{"id": "S1"}])
    assert sent == []


@pytest.mark.unit
def test_llama_generator_caches_props_and_closes_http_client(tmp_path, monkeypatch):
    import hashlib
    import httpx
    import rag.generation.rag_generation as rag_gen

    model = tmp_path / "model.gguf"
    server = tmp_path / "llama-server"
    model.write_bytes(b"gguf-bytes")
    server.write_bytes(b"bin-bytes")
    digest = hashlib.sha256(b"gguf-bytes").hexdigest()

    props_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal props_calls
        if request.url.path == "/props":
            props_calls += 1
            return httpx.Response(
                200,
                json={
                    "model_path": str(model),
                    "default_generation_settings": {"n_ctx": 4096},
                    "total_slots": 1,
                    "model_alias": "local-qwen",
                    "build_info": "b1",
                },
            )
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "prompt"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1, 2, 3]})
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}], "usage": {}},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def client_factory(*_args, **kwargs):
        kwargs["transport"] = transport
        return real_client(**kwargs)

    monkeypatch.setattr(rag_gen.httpx, "Client", client_factory)
    gen = LlamaGenerator(
        "http://127.0.0.1:8080",
        model_path=model,
        server_path=server,
        provenance={"repo": "org/m", "revision": "r1", "variant": "q4", "sha256": digest},
    )
    assert props_calls == 1
    gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})
    gen.generate([{"role": "user", "content": "hi2"}], {"type": "object"})
    assert props_calls == 1
    gen.close()
    assert gen._http_client is None
    gen.close()
    with pytest.raises(OSError, match="closed"):
        gen.generate([{"role": "user", "content": "hi3"}], {"type": "object"})


@pytest.mark.unit
def test_llama_generator_init_failure_closes_client_and_stream_caps_and_invalidates_props(tmp_path, monkeypatch):
    import hashlib
    import httpx
    import rag.generation.rag_generation as rag_gen

    model = tmp_path / "model.gguf"
    server = tmp_path / "llama-server"
    model.write_bytes(b"gguf-bytes")
    server.write_bytes(b"bin-bytes")
    digest = hashlib.sha256(b"gguf-bytes").hexdigest()

    created_clients: list[httpx.Client] = []
    real_client = httpx.Client

    def failing_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/props":
            return httpx.Response(
                200,
                json={
                    "model_path": str(model),
                    "default_generation_settings": {"n_ctx": 4096},
                    "total_slots": 1,
                    "model_alias": "local-qwen",
                    "build_info": "b1",
                },
            )
        return httpx.Response(404)

    def failing_client_factory(*_args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(failing_handler)
        client = real_client(**kwargs)
        created_clients.append(client)
        return client

    monkeypatch.setattr(rag_gen.httpx, "Client", failing_client_factory)
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        LlamaGenerator(
            "http://127.0.0.1:8080",
            model_path=model,
            server_path=server,
            provenance={"repo": "org/m", "revision": "r1", "variant": "q4", "sha256": "0" * 64},
        )
    assert len(created_clients) == 1
    assert created_clients[0].is_closed

    props_calls = 0
    consumed = 0
    completion_mode = {"kind": "fail"}

    class LargeStream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal consumed
            for _ in range(5):
                consumed += 1
                yield b"y" * 400_000

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal props_calls
        if request.url.path == "/props":
            props_calls += 1
            return httpx.Response(
                200,
                json={
                    "model_path": str(model),
                    "default_generation_settings": {"n_ctx": 4096},
                    "total_slots": 1,
                    "model_alias": "local-qwen",
                    "build_info": "b1",
                },
            )
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "prompt"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1, 2, 3]})
        if request.url.path == "/v1/chat/completions":
            if completion_mode["kind"] == "fail":
                return httpx.Response(503)
            if completion_mode["kind"] == "stream":
                return httpx.Response(200, stream=LargeStream())
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}], "usage": {}},
            )
        return httpx.Response(404)

    def ok_client_factory(*_args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(**kwargs)

    monkeypatch.setattr(rag_gen.httpx, "Client", ok_client_factory)
    with LlamaGenerator(
        "http://127.0.0.1:8080",
        model_path=model,
        server_path=server,
        provenance={"repo": "org/m", "revision": "r1", "variant": "q4", "sha256": digest},
    ) as gen:
        assert props_calls == 1
        with pytest.raises(OSError, match="HTTP 503"):
            gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})
        assert gen._cached_props is None

        completion_mode["kind"] = "stream"
        with pytest.raises(ValueError, match="byte limit"):
            gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})
        assert props_calls == 2
        assert consumed == 3
        assert gen._cached_props is None

        completion_mode["kind"] = "ok"
        out = gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})
        assert out["text"] == "{}"
        assert props_calls == 3


@pytest.mark.unit
def test_scheduler_cleanup_on_wait_exception_and_input_validation():
    from rag.generation.runtime.scheduler import SlotScheduler

    sched = SlotScheduler(1)
    with pytest.raises(ValueError, match="invalid priority"):
        with sched.slot(priority=True):  # type: ignore[arg-type]
            pass
    for bad_timeout in (float("nan"), float("inf"), -0.5, True):
        with pytest.raises(ValueError, match="invalid timeout"):
            with sched.slot(timeout=bad_timeout):  # type: ignore[arg-type]
                pass

    class Boom(BaseException):
        pass

    calls = 0

    def flaky_clock():
        nonlocal calls
        calls += 1
        if calls == 4:
            raise Boom("clock failed")
        return 0.0

    flaky_sched = SlotScheduler(1, clock=flaky_clock)
    with flaky_sched.slot():
        with pytest.raises(Boom):
            with flaky_sched.slot(timeout=1.0):
                pass
    assert flaky_sched.snapshot()["waiting"][0] == 0
    with flaky_sched.slot():
        pass


@pytest.mark.unit
def test_pipeline_forwards_cancelled_to_verifiers_and_wraps_pack_errors():
    import threading
    from rag.generation.contracts.errors import GenerationUnavailable
    from rag.generation.pipeline import GroundedTaskPipeline, TaskSpec, Verdict, GenerationCancelled
    from rag.generation.runtime.budget import TRIM_SENTENCES
    from rag.generation.runtime.sampling import GROUNDED_QA

    class OfflinePackGenerator:
        context_tokens = 2048
        max_new_tokens = 256
        output_ceiling = 256
        identity = {"adapter": "offline"}

        def count_messages(self, _messages):
            raise OSError("llama-server unreachable during pack")

        def generate(self, *_args, **_kwargs):
            raise AssertionError("should not generate")

    spec = TaskSpec(
        name="t.pack",
        version="1",
        profile=GROUNDED_QA,
        max_new_tokens=128,
        build_messages=lambda _i, ev: [{"role": "user", "content": str(ev)}],
        build_schema=lambda _i, _ev: {"type": "object"},
        validate=lambda v, _i, _ev: v,
        min_evidence=0,
    )
    with pytest.raises(GenerationUnavailable):
        GroundedTaskPipeline(OfflinePackGenerator()).run(spec, {}, [])

    # Whitespace-only slice during TRIM_SENTENCES maps cleanly to prompt_over_budget.
    class TightGenerator:
        context_tokens = 512
        max_new_tokens = 256
        output_ceiling = 256
        identity = {"adapter": "tight"}

        def count_messages(self, messages):
            return len(messages[0]["content"]) * 20

        def generate(self, *_args, **_kwargs):
            raise AssertionError("should not generate")

    trim_spec = TaskSpec(
        name="t.trim",
        version="1",
        profile=GROUNDED_QA,
        max_new_tokens=64,
        build_messages=lambda _i, ev: [{"role": "user", "content": ev[0]["text"]}],
        build_schema=lambda _i, _ev: {"type": "object"},
        validate=lambda v, _i, _ev: v,
        trim=TRIM_SENTENCES,
        min_evidence=1,
    )
    res = GroundedTaskPipeline(TightGenerator()).run(
        trim_spec, {}, [{"id": "S1", "text": (" " * 40) + "Nội dung rất dài." * 5}]
    )
    assert not res.ok and res.error_code == "prompt_over_budget"

    # RunContext.run() forwards cancelled event into dependent verifier calls.
    cancel = threading.Event()
    calls = []

    class CancelVerifierGen:
        context_tokens = 2048
        max_new_tokens = 256
        output_ceiling = 256
        identity = {"adapter": "ok"}

        def count_messages(self, _messages):
            return 20

        def generate(self, *_args, **_kwargs):
            calls.append("gen")
            cancel.set()
            return {"text": "{}", "finish_reason": "stop", "usage": {}}

    sub_spec = TaskSpec(
        name="t.sub",
        version="1",
        profile=GROUNDED_QA,
        max_new_tokens=64,
        build_messages=lambda _i, _ev: [{"role": "user", "content": "sub"}],
        build_schema=lambda _i, _ev: {"type": "object"},
        validate=lambda v, _i, _ev: v,
        min_evidence=0,
    )

    def verifier(val, ctx):
        ctx.run(sub_spec, {}, [])
        return Verdict(val)

    parent_spec = TaskSpec(
        name="t.parent",
        version="1",
        profile=GROUNDED_QA,
        max_new_tokens=64,
        build_messages=lambda _i, _ev: [{"role": "user", "content": "parent"}],
        build_schema=lambda _i, _ev: {"type": "object"},
        validate=lambda v, _i, _ev: v,
        verifiers=(verifier,),
        min_evidence=0,
    )
    with pytest.raises(GenerationCancelled):
        GroundedTaskPipeline(CancelVerifierGen()).run(parent_spec, {}, [], cancelled=cancel)
    assert calls == ["gen"]
