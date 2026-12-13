# RAG subsystem

## Lumi demo runtime

The public Tutor and quiz inference path is the AI Service, whose OpenRouter
adapters use the shared PostgreSQL budget ledger. The PR #53 indexing/data-plane
API is included for durable ingestion and retrieval work, but Compose keeps its
online serving disabled and its worker behind the `data-plane` profile. Do not
enable local deterministic embeddings, local OCR, or direct provider calls from
this service for the demo; it must use the same approved, budgeted inference
boundary before it serves student requests.

`services/rag/` is the bounded RAG codebase. The packages below it are stages of
one pipeline; they are not separate microservices.

```text
idp -> chunking -> embedding/indexing -> search -> retrieval/fusion
    -> rerank -> packing -> generation -> citations
```

`idp/` owns only file ingestion, OCR, layout/structure extraction, normalization,
quality checks and canonical source export. It must not import or own embedding,
BM25, vector search, reranking, context packing or generation.

All RAG phase packages now exist under this root. They are extracted from the
prototype without algorithm changes, and each phase has an explicit ownership
boundary. The current prototype in `tools/idp` is a reference/evaluation
implementation; it is not a runtime dependency. Parity tests remain in place
until each extracted phase is reviewed and promoted.

The top-level `pipeline.py` is an orchestration composition only. It does not
turn the phases into separate microservices or introduce a new endpoint.

The runtime boundaries are explicit:

- `indexing.load_index_bundle()` validates and returns immutable corpus artifacts.
- `retrieval.corpus.load_retriever()` composes those artifacts into query serving.
- `packing.fit_evidence()` owns final whole-record prompt-budget fitting through
  callbacks; it does not import generation schemas.
- `generation` validates model output, while `citations` owns source quote/span
  mapping and review.

## End-of-lesson quiz draft prototype

Use the API to propose observable objectives from the teacher's lesson summary,
then pass the objectives the teacher confirms to the draft command:

```powershell
python -X utf8 -m tools.rag.lesson_quiz_demo --demo --nim --plan
python -X utf8 -m tools.rag.lesson_quiz_demo --demo --nim --count 2 --objective "Tính Δ từ hệ số" --objective "Xét dấu Δ để xác định số nghiệm thực"
```

The draft's coverage report maps each confirmed objective to retained question
IDs according to a separate model judgment. A missing objective or an omitted
judgment is visible even when the requested question count was met.

From the monorepo root:

```powershell
python -X utf8 -m tools.rag.lesson_quiz_demo --demo
python -X utf8 -m tools.rag.lesson_quiz_demo --demo --taught=
```

The first command replays the Delta fixture without a model. The same
retrieved passage contains the taught Delta rule and the excluded root formula.
The expected result is one draft, one rejection for going outside the lesson,
and one rejection for an unverifiable quote. The second command returns
`needs_scope` without retrieval or model inference.

For live generation, start the existing loopback llama.cpp server and pass its
configuration as `--demo --models models.json`. The JSON must contain a
`generator` object with the `LlamaGenerator` settings and model provenance.
For an existing local corpus, use `--corpus INDEX --models models.json
--source-id ID --taught "…" --excluded "…" --count 3`. This also requires an
`encoder` object matching the index and `OnnxBgeM3` settings. The corpus CLI is
for operator-owned local data. A service caller must provide a fresh grant check.

The prototype generates short-answer teacher drafts with an exact source quote
and asks the reviewer to solve each question before seeing the proposed answer,
then compare the answers and review the explanation. A valid quote verifies its
presence in the retrieved text. Educator approval and student delivery belong to
Learning.

With `NVIDIA_API_KEY` already in the environment, `--demo --nim` runs the
Delta lesson through the API. To try another lesson, select a UTF-8 text file
containing paragraphs separated by blank lines. Selected excerpts are sent to
NVIDIA NIM for inference:

```powershell
python -X utf8 -m tools.rag.lesson_quiz_demo --nim --lesson-file lesson.txt --taught "Nội dung đã dạy" --excluded "Nội dung chưa dạy"
python -X utf8 -m tools.rag.lesson_quiz_eval --split holdout
```

Repeat `--paragraph` to restrict retrieval to teacher-confirmed paragraph
numbers. Numbering starts at 1 and ignores blank separators. If a single
paragraph mixes taught and untaught material, pass a narrower excerpt for review.

The evaluation uses synthetic lesson passages and hidden labels for correct,
out-of-scope, and incorrect-answer candidates. It separately prints live drafts
for human inspection. Omit `--split holdout` to include the diagnostic lessons.
`--probes-only --output benchmark.json` scores the reviewer and saves each outcome.
The report includes precision, recall, F1, scope leakage, wrong-answer escape
rate, and scored coverage. An API failure or missing verdict lowers coverage;
it does not count as a correct rejection. Generated draft quality needs separate
labels from an audit of the generated questions.

## Adaptive LLM answerer and independent grounding

`answer_policy="adaptive_answer"` uses the injected LLM generator without an
MRC reader. With `answer_form="factoid"`, validation requires one claim of at
most 15 words that is an exact contiguous substring of its cited evidence. An
output that misses this constraint is retained as `answer_form="explanation"`
with `answer_form_fallback=true` instead of becoming a generation failure.
`answer_form="explanation"` permits up to three evidence-cited claims for
comparisons, procedures, summaries and multi-part questions. The policy preserves subject, relation,
time, location and qualifiers, and returns `insufficient_evidence` when no
requested part is supported. The policy is also available as
`--policy adaptive_answer` in `public_e2e.py`.

Grounding is a separate decision from generation. When a `ClaimVerifier` is
injected, it checks `question_match` and an exact source quote for every retained
claim rather than relying on an answerer confidence score. With
`on_verifier_error="refuse"`, verification failures become
`insufficient_evidence`; verification can only filter claims, never rewrite them.
This second model call is optional and its latency is recorded separately.
`public_e2e.py --verify --verifier-kind span` selects `SpanClaimVerifier`, which
lets the verifier choose a source-mapped span instead of copying a free-form
quote. In two 16-case development probes, adaptive generation with the Ultra
span verifier measured F1 **0.7816** on the clean cohort and **0.4880** on the
error cohort, with negative abstention **3/5** and **3/8** respectively. These
small diagnostics do not establish production quality or justify enabling
verification by default.

`public_e2e.py --verify --verifier-kind binary` selects the opt-in
`BinaryAnswerabilityVerifier`. It reviews every claim against the original
question and its cited evidence, returns one boolean answerability decision per
claim and never rewrites an answer. Invalid or incomplete decisions fail closed.
It is not enabled by default.

On the 1,000-case development sample, `nvidia/nemotron-3.5-super-vl-120b-a12b`
without a verifier measured F1 **0.7223**, negative abstention **156/304
(51.32%)**, p50 **2.45 s** and p95 **3.68 s**. Its strict span verifier changed
these to **0.7154**, **178/304 (58.55%)**, **3.28 s** and **5.24 s**. A separate,
zero-ID-overlap 1,000-case validation sample measured F1 **0.7327**, negative
abstention **159/305 (52.13%)**, p50 **4.72 s** and p95 **6.93 s** with the same
frozen span-verifier configuration. No generation failed in that run and no
parameter was changed on the independent sample. Thus the verifier did not
reproduce its development abstention gain, and none of these candidates meets
the production target. A separate binary answerability probe measured F1
**0.7161**, negative abstention **170/304 (55.92%)** and p50/p95 **3.39/6.26 s**
on the same development sample. On the independent sample it measured F1
**0.7354**, negative abstention **165/305 (54.10%)** and p50/p95 **4.38/6.37 s**,
with no generation failure and no retuning. This is a better balanced candidate,
but still not production quality.

The unscoped corpus retrieval also means a passage-scoped
ViQuAD negative is not necessarily unanswerable: source review found valid answers
such as `Orléans` and `Stade de France` in other corpus passages. Negative
abstention therefore must not be optimized as a pure unsupported-answer metric
without a semantic audit of the retrieved evidence. In a 64-case audit of answered
negatives, the judge found **40** correct answers, **3** partial answers and **21**
incorrect answers. This confirms both label noise and real relation errors; it
is not independent human validation or a production abstention score. In the
matching 64-case positive audit, **62** answers were fully correct, **1** partial
and **1** incorrect. Positive semantic quality therefore must not be inferred
from lexical F1 alone, but the negative relation errors still block production.

A fresh combined-corpus pilot evaluated 16 cases each of multi-turn, multi-hop
and reasoning with the unverified Super-VL answerer. Citation-free F1 was
**0.5744**, **0.8068** and **0.6507**; fully correct semantic-judge rates were
**14/16**, **14/16** and **12/16**, respectively. All 48 cases received a verdict.
The multi-turn run used real dialogue replay on `sequential_state`, with p50/p95
latency **12.51/24.31 s** including replay. These are small diagnostic results,
not production certification: lexical F1 penalizes valid conversational
paraphrases and some noisy references, while the model judge is not independent
human annotation.

Expanded frozen runs measured F1 **0.3976** on 64 multi-turn cases, **0.5981**
on 96 multi-hop cases and **0.6396** on 256 reasoning cases. Prompt source hit
was **75%**, **100%** and **99.61%**, respectively; joint source coverage was
**75%**, **87.5%** and **80.08%**. No generation failed. These broader results
supersede optimistic interpretations of the 16-case pilots. Forcing structured
synthesis on the same 96 multi-hop IDs raised F1 to **0.6777** (paired delta
**+0.0796**, bootstrap 95% CI **+0.0093..+0.1550**), with 16 clear gains and 7
clear losses. It remains an experiment, not a global routing default or a
production-quality result; latency from differently concurrent runs is not
considered comparable. An integrated Super-VL planner on those 96 IDs reached
F1 **0.7342**, answered **91/96**, and joint source coverage **92.71%**. Its
paired F1 gain over adaptive was **+0.1361** (95% CI **+0.0669..+0.2098**);
the smaller gain over forced synthesis had a CI crossing zero. p50/p95 latency
was **8.11/17.59 s**, so the planner is also not a production candidate yet.
Its semantic judge rated **90/96** answers fully correct, with **2** justified
and **3** unjustified abstentions and **1** incorrect answer. This is a strong
multi-hop diagnostic, but it is not independent human validation or an F1
**>=0.9** result.

On all 256 reasoning IDs, the integrated planner measured F1 **0.7181** versus
**0.6396** for adaptive, answered **236/256** versus **211/256**, and joint
source coverage **91.02%** versus **80.08%**. p50/p95 was **9.98/16.96 s**;
no generation failed, but this remains below the quality and latency targets.

## Optional Vietnamese MRC reader

The default answer policies remain local-generator based.  A non-commercial,
opt-in `answer_policy="vi_mrc"` is available through
`services.rag.generation.vi_mrc_reader.ViMrcReader`.  It loads a caller-provided
local `nguyenvulebinh/vi-mrc-large` checkpoint and optional adapted QA head,
using the pinned reader settings `top_passages=10`, `fast_top_passages=3`,
`retry_passages=3`,
`deep_retry_passages=0` (opt-in), `max_length=384`, `stride=128`,
`max_answer_tokens=64` and null-margin threshold `5`. Serving uses an
adaptive passage budget: it reads the top three passages on the common path,
then retries with three lexically selected passages when that pass abstains or
has a null margin below `5.0`; when a deep pass is explicitly enabled, it scans the
configured pool only after that retry also abstains. Phrase-aware retry
selection keeps entity phrases such as `Nam Kinh` together. A third deep MRC
pass is disabled by default on CPU; callers that do
not use the generator fallback may opt into it explicitly.
Source-bound definition, proposition and enumerated-list spans may
be accepted only when the requested cue is present in the same evidence text;
the null threshold is not relaxed globally. If structured synthesis fails
validation, the pipeline falls back to the same authorized MRC evidence and
records that decision in the trace. The adaptive decision, selected passage
IDs and retry depth are included in the reader trace and identity, so benchmark
and deployment runs remain reproducible. The larger candidate pool does not
imply a full-pool forward pass on the common path.
For a production deployment, pass a complete per-file SHA-256 `model_manifest`
and set `require_model_manifest=True`; the reader rejects an un-attested
checkpoint. The benchmark artifact used during development has no such
manifest, so its identity reports `model_manifest_sha256: null` and it is not a
production release artifact.
The `public_e2e.py` and `dialdoc_multiturn_e2e.py` benchmark CLIs accept
`--mrc-device cpu|cuda` (default `cpu`). On 125 context-disjoint development
cases, FP32 CUDA produced identical answers and statuses to CPU on all 125 cases;
end-to-end latency was p50 **1.71 s** and p95 **2.34 s**, versus **2.35 s** and
**7.27 s** on CPU. This is a runtime parity result, not a held-out quality claim.
Tail recovery beyond the fitted reader evidence accepts an answer only when its
null margin meets `retry_margin_threshold`; the trace records the margin, floor
and acceptance decision. The primary reader's null-margin threshold is unchanged.
A frozen comparison of the reader-default primary null margin **5** against the
pilot value `-2` was evaluated on the same 1,000-case ViQuAD validation sample.
Null margin 5 preserved quality within **0.0031 F1** (**0.8018** versus
**0.8048**) while increasing negative abstention from **92/304 to 126/304**;
latency was p50 **3.11 s** and p95 **3.94 s** on CUDA. A following frozen
candidate combined null margin 5 with 8 passages and fast path 3. On the same
held-out sample it improved F1 to **0.8346** and negative abstention to
**120/304**, versus **0.8048** and **92/304** for the pilot baseline, with p50
**2.90 s** and p95 **3.97 s**. This is the best balanced serving candidate, not
a production-quality claim: negative abstention remains only **39.47%**. Both
benchmark CLIs accept `--mrc-top-passages` and `--mrc-device` for this runtime.
A second 1,000-case sample drawn from the remaining validation cases, with zero
ID overlap with the selection sample, measured F1 **0.8146**, negative
abstention **132/305 (43.28%)**, p50 **3.34 s** and p95 **6.86 s**. No parameter
was changed on this independent sample; these figures are a stability check,
not a paired baseline comparison or a production-quality claim.
For `nội dung` and `danh sách/ở đâu` questions, a second source-bound sentence
reranker can prefer an exact evidence sentence containing the answer cue (for
example `đầy đủ hơn tại ...` or `nội dung ... bao gồm ...`). Essence/core
questions can similarly return the exact noun phrase before `là cốt lõi`.
Why/causal questions use the same bounded reranker only when the selected
sentence has a causal cue (`do`, `vì`, `bởi`, `nhằm`, or `với niềm tin`) and
strong topic overlap. Location/causal lexical recovery and English-equivalent
recovery do not replace a span that already meets the reader's null-margin
threshold. These gates are query-class-specific, preserve source offsets, and
never lower the general null threshold; their reason is recorded in `reader_trace`.
Temporal recovery has the same confident-span guard and requires two distinctive
terms, an adjacent query phrase or a declared event cue. Contextual expansion
keeps the original confident span available to the compact selector without
shortening completed lists. List/definition completion cannot rescue a candidate
whose original null margin is below `-8.0`; extreme-negative candidates therefore
remain abstentions even when their source text has a completable shape. The
original margin is retained when a bounded completion lowers the expanded
span's margin, and boolean questions do not use compact-span shortening.
Function recovery cannot accept a negative-margin candidate. Bounded fact
completion may restore a full date, a related second year or a complete
administrative place hierarchy only when the longer candidate is in the same
source, contains the selected span and independently meets the configured null
threshold. It does not expand ranges or low-confidence spans. Only a selected
bare year can expand into a fuller date; a complete day/month/year is never
extended into the next clause. A second year is retained only with an explicit
completion cue such as `khánh thành`, not an unrelated later institution date.
Administrative places prefer the most complete hierarchy before the shortest
representation.
Event/outcome questions such as `Điều gì đã xảy ra khi ...?` use one additional
bounded pass only when the fast reader finds a high-confidence setup span. The
pass scans the already-authorized reader pool and links an event-bearing
sentence to a transition sentence (`do đó`, `trở thành`, `kết quả`, ...) from
the same article marker. A confident first pass scans the authorized pool for a
source-bound outcome before paying for another MRC pass; if that prefetch finds
no candidate, the configured full pool is used as before. The candidate must
also overlap the event's informative query terms, so a generic transition or
the reverse event in the same article is not enough. It returns that exact
source span and records `event_outcome_source`; it does not retrieve new
documents or generate an unsupported consequence.
A source list with a very low model null margin is accepted only with an explicit
enumeration cue, independently separated entries, valid source offsets and topic
overlap. An unrelated list does not pass this route, and the general null
threshold is unchanged.
An optional `mrc_generator_fallback=True` makes one direct-answer generator
call over already-fitted evidence after both reader and authorized recovery
abstain. It is disabled by default because a passage-scoped negative benchmark
can contain related facts that a generator may incorrectly answer. When
enabled, the normal JSON/citation validator still applies; a failed call leaves
the safe abstention unchanged. Count
`generator:mrc_abstention_fallback` separately in latency and
negative-abstention dashboards before enabling it for a deployment.
Use `vi_mrc_config()` from `services.rag.pipeline` for the matching Vietnamese
retrieval profile. It defaults to twelve primary seeds; conversational benchmarks
may explicitly opt into `vi_mrc_config(seed_limit=16)` when rank-11–16 evidence
needs to remain in the prompt. The larger pool is not the direct-QA default.

The Vietnamese profile keeps the original chunk packer for accented queries.
When a query is entirely unaccented and the accent-folded lexical arm is
actually selected, it switches to a bounded fused-candidate passage packer
(`rank_lexical`, bigram-aware). This is a generic fallback for users typing
without Vietnamese diacritics; it is not a source- or answer-specific rule.
The passage route is recorded in `trace.passes[*].passage_selection` and falls
back to the validated chunk route if no passage fits.

The model directory and QA-head file are external artifacts: they are not
downloaded or committed here.  Callers must provide artifact provenance and
should provide a per-file SHA-256 manifest.  The reader returns exact evidence
offsets and the pipeline maps them into the normal citation contract.  When
enabled, an abstention may run bounded lexical/date recovery over still-
authorized source texts and re-read at most three recovered passages; a
recovered answer is accepted only with a positive reader margin or the checked
relative-year rule.  This is an experimental non-commercial path; it is not
the default policy or a production quality claim.

## Optional bounded multi-hop planner

`RagPipeline` accepts an opt-in `multihop_planner`. The planner may return a
validated `MultiHopDecision` in `services.rag.retrieval.multihop`: `direct`
keeps the raw request, `rewrite` is available to caller-owned planners, and
`decompose` keeps the raw request plus at most three bounded subqueries. The
generator planner returns only additional queries; retrieval always includes
the original user question, so an incomplete or lossy rewrite cannot replace it. Each
retrieval still runs through the caller's fresh authorization callback; only
authorized evidence is merged before normal packing and generation. The
planner never supplies evidence or answer text. `GeneratorMultiHopPlanner`
uses the injected generator and is gated by follow-up, composite and chained-
relation structure. Three independently interrogative clauses can be split
locally without an additional planner round; ambiguous or dependency-bound
questions remain model-planned. A decision can mark that the final answer must synthesize
multiple facts. For synthesis questions, the pipeline uses a structured answer
contract: up to four short evidence-linked facts, a compact operation label,
one concise answer and validated source IDs. Before final fitting, a
multi-hop context is compacted to at most four overlap-ranked records per
executed query arm, including follow-up arms, and identical text from different
source IDs is deduplicated. This is query-driven prompt packing, not a
corpus-specific answer rule. The trace retains only these
bounded facts and operation label, not hidden chain-of-thought. Direct and
state-resolved single-fact questions keep Vi-MRC under `answer_policy="vi_mrc"`.
The baseline generator uses the same structured contract for direct questions
as well, so planner coverage does not decide whether its output is structured.
Query structure also selects
structured synthesis if planning fails, so a failed planner response does not
send a comparison or relation chain to the extractive reader. If structured
JSON is truncated, the pipeline retries once with the smaller direct-answer
contract over the same fitted evidence; this does not widen authorization or
retrieval. If the planner-merged evidence yields a valid abstention, the pipeline
also makes one bounded attempt over the original query's evidence, including at
most twelve already-ranked and freshly authorized records. A valid answer from
that fallback replaces the abstention; otherwise the abstention remains. The
selected strategy and answer contract versions are recorded in the pipeline identity
and trace. This is an experimental route; source-ID validation does not prove
semantic entailment, so it must be evaluated against held-out and human-reviewed
cases before a production claim. Explicit age-comparison questions use a
deterministic date-ordering operator when both named birth dates are present in
the fitted evidence, avoiding planner and answer-generation calls. Otherwise
they fall back to the structured generator route. Callers needing deterministic routing can use
`CallableMultiHopPlanner` and set `MultiHopDecision.requires_synthesis`.
For a narrow status/requirement form (for example, ``tình trạng X và Y đặt ra
những yêu cầu nào``), the planner may add one local facet probe for the first
status phrase. The probe is retrieval-only, bounded by the same query budget,
and is recorded in `trace.multi_hop.queries`; it does not supply answer text.
Conversation `context_hint` is retained for retrieval and generation when the
query contains an explicit or generic reference, or shares enough meaningful
topic terms; self-contained questions keep the original query isolated from
unrelated turns.

The default remains planner-off for backward-compatible latency and budget
behavior. Evaluation harnesses enable it explicitly with `--multi-hop`, and
record the planner identity and decision under `trace.multi_hop`.

`PlannedEvidenceRetriever` is a separate experimental retrieval-only path. It
adapts the same planner decision to an `EvidencePlan`, preserves the original
query as a fallback, and packs the highest-ranked available item for every
required need before spending budget on optional records. Its coverage trace
reports item allocation only; it is not a semantic answerability judgment.
`max_concurrent_needs` defaults to one. Values above one run independent initial
needs in bounded parallel while serializing authorization checks and preserving
result order; follow-up needs remain sequential. A latency candidate is
`BAAI/bge-reranker-base` at revision `2cfc18c9415c912f9d8155881c133215df768a70`,
using an FP32 ONNX export with `OnnxCrossEncoder` and
`max_concurrent_needs=2`. This is still an experimental serving choice, not a
production default or a reason to quantize weights. Setting
`rerank_limit=fusion_limit` lets the existing reranker score the whole bounded
candidate union instead of only the RRF head. `always_plan=True` on
`GeneratorMultiHopPlanner` opts into a planner call even when the legacy gate
would return direct; the default gate is unchanged. In this mode, follow-up
responses include evidence-bound resolutions. Their answer must occur in the
cited evidence. `query_uses` records which resolution each follow-up query uses,
so aliases do not have to reproduce the entire answer verbatim. Neither option
changes the default `RagPipeline` route or establishes production quality.

## Optional conversation state and query writing

`services.rag.retrieval.conversation_state` provides a bounded
`ConversationStateManager` for one conversation. It can retain a short summary,
the previous user query, explicit entities, task state, retrieved source IDs and
capped snippets. The previous query keeps the answer summary attached to the
turn that introduced it, which allows follow-up references such as `nó` or `cái
này` to be resolved without prepending an unrelated answer. Generic demonstratives
`này/ấy` and a leading continuity marker `còn` also opt into state rewriting;
standalone questions such as `ngày nào` do not trigger that path by themselves.
Source IDs are audit
metadata only: every turn still performs a fresh authorization check, and
snippets are never evidence. Applications that own summarization can call
`update(...)`; `record_result(...)` stores only bounded answer/evidence metadata
and the current query. When a cited claim is a compact entity (for example,
`Clark Gable`), it is retained ahead of the source title so a later pronoun
resolves to the answer rather than to the page that happened to contain it.
Numeric/date/list values such as `Hơn 60 quốc gia` are deliberately excluded
from entity memory; they are answers, not durable conversation subjects.

`RagPipeline.answer(..., conversation_state=manager)` connects this state to a
single turn: it resolves reference queries before retrieval, performs the usual
fresh authorization and retrieval, then records the returned answer metadata.
Pass a manager scoped to that conversation on each turn; do not share one
manager between users or conversations. The state is a retrieval hint, never
evidence, and every returned claim still needs current-turn source citations.
Before reading the state, the pipeline compares its source IDs with the current
authorized sources and clears it if any prior source has lost access. The trace
sets `trace.conversation_state.invalidated_previous_state` when this happens.
After each recorded result, unreviewed old entity anchors are cleared; compact
cited answer entities are preferred, followed by cited source titles, and the
latest answer summary remains the fallback anchor. Callers with an entity
extractor can set reviewed entities through `manager.update(entities=...)`.
Without this argument, the pipeline remains stateless for backward compatibility.

An optional `conversation_query_rewriter` factory can inject
`ModelConversationQueryRewriter`. It returns a boolean `rewrite_required` and one
standalone query, keeps the original query as a fallback on invalid output or
uncertainty, and caches the decision within each turn. The pipeline retrieves both
original and rewritten forms when a rewrite is useful. This is opt-in and does not
change the deterministic default or establish production quality. On the 64-case
multi-turn development cohort, model-assisted semantic review found 41/64 fully
correct answers versus 44/64 for the deterministic baseline, with 7/64 justified
and 3/64 unjustified abstentions in both configurations. The model rewrite was
therefore rejected and was not evaluated on the independent cohort.

`ConversationStateQueryWriter` implements the existing planner contract. Pass it
as `multihop_planner` to rewrite reference-heavy questions (for example,
`"vai nổi tiếng của ông ấy?"` → `"Clark Gable: vai nổi tiếng của ông ấy?"`)
before retrieval. The pipeline retrieves both the original and resolved query
with its bounded multi-hop merge, so an imperfect rewrite can retain the
original result. The answer stage receives a standalone form such as
`"Vai nổi tiếng của Clark Gable là gì?"` only when the anchor is compact and
the reference is an entity-level follow-up. Proposition references (for example,
`"Đây là tiền đề khách quan nào?"`) and compound multi-question
turns remain in the user's wording rather than being forced into a false
substitution. This keeps retrieval broad while keeping the reader's question
grammatical. Reference queries may therefore use one additional retrieval
pass. Standalone questions remain unchanged. The writer is deterministic and
local; an LLM query writer can later implement the same `plan(SearchRequest) -> MultiHopDecision`
contract without changing answer generation. When the resolved query exposes a
relation or comparison chain, the writer also marks `requires_synthesis=true`, so
the final route uses the structured evidence contract instead of returning only
the first extractive span. The resolved query, reason and anchor are recorded
under `trace.query_understanding`; `trace.evidence_diagnostic` records which
retrieved items survived evidence packing.

For a clearly bounded casual message such as `Xin chào`, `bạn là ai` or `cảm ơn`,
the pipeline answers through `generator:conversation` without retrieval or citations.
This gate does not infer a document question from a greeting and does not send an
ambiguous or document-related query to the casual path. The response is still
model-generated and is not marked as semantically grounded. Other open-ended
conversation remains outside this deterministic gate.

For a conversation-aware deployment, compose the writer with
`ConversationAwareMultiHopPlanner(state_writer, generator_planner)`. The state
writer resolves references first, then the generator planner may add a bounded
decomposition. A planner that implements `plan_follow_up(...)` can request one
additional query after the first authorized evidence pass. The follow-up gets
the retrieved records and executed query list, so a chain such as “chồng của
Carole Lombard” → “Clark Gable” → “vai nổi tiếng” can be resolved without
creating a second retrieval pipeline. Direct queries keep one retrieval pass.

## Benchmark evidence and release gate

The current development artifact has three separate, reproducible checks. A fresh
160-case ViQuAD holdout run with `answer_policy="vi_mrc"` and the direct profile
(`top_passages=10`, `fast_top_passages=3`, `retry_passages=3`) measured citation-free
lexical F1 **0.9508**, positive answered **128/128**, source hit@10 **0.9922**,
negative abstention **30/32**, latency p50 **1.94 s** and p95 **5.12 s**. The
32-case sequential-state DialDoc run (the same local Vi-MRC reader and bounded
source-bound multipart plus event/outcome route) measured citation-free lexical
F1 **0.7922**, answered **32/32**, retrieval hit@10 **0.9375**, prompt source
hit **1.0**, latency p50 **2.76 s** and p95 **4.91 s** on the current CPU run.
The event/outcome route
changed one case (the answer-bearing source was rank 12) and added a bounded
second reader pass only for that query class. A held-out 28-positive/4-negative
reasoning/multipart suite (bounded planner, 32 cases; measured before the
accent-gated packing change) measured
**28/28** positive answers, **4/4** correct negative abstentions, prompt
evidence recall **1.0**, retrieval recall@10 **0.9881**, latency p50 **4.67 s**
and p95 **14.22 s**; prompt fact completeness was **28/28**, with no
prompt-budget drops. It has no reference-based
semantic F1 scorer yet. These are diagnostic metrics, not a semantic-judge score: the
multi-turn set contains annotation/source mismatches, and the runs use public
Wikipedia-derived text with a non-commercial `vi-mrc-large` artifact.
After the outcome-topic and low-margin-list guards, a separate 32-case replay
with the original base QA head (not the adapted head used by the run above)
measured citation-free lexical F1 **0.7509**, answered **31/32**, retrieval
hit@10 **0.9375**, latency p50 **2.69 s** and p95 **5.13 s**. This replay is a
regression diagnostic and is not directly comparable with the **0.7922** run.

An audited full-pipeline rerun with distinct case files and the guarded reader measured
citation-free lexical F1 **0.9423** on holdout (positive answered **128/128**,
negative abstention **30/32**, latency p95 **10.76 s**) and **0.8373** on confirmation
(positive answered **127/128**, negative abstention **29/32**, latency p95 **9.58 s**).
A previous confirmation command omitted `--cases` and therefore repeated the holdout;
its result must not be treated as confirmation evidence. The confirmation gap means
the direct route has not met the **0.9** release target even though the holdout passed it.
The reader-12 candidate-preservation and abstention fixes were rerun end to end on
both later splits. The third split measured citation-free F1 **0.8623**, positive
answered **123/128**, negative abstention **27/32** and p95 **13.91 s**; the
confirmation split measured **0.8682**, **127/128**, **30/32** and p95 **11.38 s**.
These are improvements over their preceding runs but remain below the release
target, and the latency tails are not a production SLO. A separate generator-
fallback A/B rescued **4/5** positive abstentions but reduced third-split negative
abstention from **27/32 to 10/32** with p95 **31.69 s**, so that fallback remains
disabled rather than being used to inflate positive coverage.
The final reader-14 regression after date/location completion guards measured
citation-free F1 **0.8535** on third and **0.8657** on confirmation, with
negative abstention **28/32** and **30/32** respectively. Their p95 values were
**6.42 s** and **5.50 s**. Generator variance remains visible across repeated
runs, so earlier higher reader-12 scores are not presented as the current result.
Cross-route regression after the boolean and completion-base-margin guards kept
multi-turn near its preceding result: citation-free F1 **0.7638**, **32/32**
answered, p95 **10.10 s**, and **26/32** model-assisted correct answers with three
judge errors. Fresh 32-case VIMQA measured **0.8133**, **32/32** answered, p95
**29.21 s**, and **28/32** model-assisted correct answers. Its lexical decrease
from the earlier **0.8411** run was driven mainly by a longer but judge-confirmed
correct Sherman explanation, so lexical F1 alone must not be read as a semantic
regression. HotpotQA retained citation-free F1 **0.8810**, **12/12** answered,
and reached **12/12** model-assisted correct answers, but p95 increased to
**20.45 s**. These small diagnostics and their latency tails do not establish
production quality for the combined pipeline.
A subsequent guard separates list-location questions from ordinary location
questions without weakening the confident-span control. A fresh 32-case
multi-turn E2E run measured citation-free F1 **0.7744**, **31/32** answered,
prompt source hit **1.0**, p50 **2.93 s** and p95 **5.00 s**. The intended list
case improved from F1 **0.4** to **1.0** with an exact source citation. A separate
structured-generation case also changed from **0.4444** to **0.8** without using
this guard, so the aggregate delta is not attributable to the guard alone.
For the remaining rank-12 function-selection case, a full 14-passage reader
experiment still selected an incorrect function sentence (F1 **0.1837**) and took
**18.63 s**; widening the reader pool is therefore not a production remedy.
A full model-assisted semantic review of the 32 multi-turn development answers
judged 28 cases, with three judge errors: **27/32** were correct. The explicit
incorrect case is the known source/reference year mismatch; the other unresolved
case is the rank-12 function-selection abstention. Retrying all three judge
errors produced the same schema-validation failures, so they remain unjudged
rather than being counted as correct. Consequently the low lexical F1 must not be
interpreted as that many independent semantic failures, but the abstention,
unjudged cases and model-assisted protocol still do not establish production
quality. No code was changed from this review.
A structured-reasoning fallback was also tested for that abstention. Both the
initial answer and one repair selected the broad S1/S3 coverage descriptions
instead of the requested third-party liability relation in S13, at roughly 22
seconds for the two calls. The frozen artifact lacked `record.source_spans` for
offline citation mapping, but the selected relation was already wrong. This
fallback was rejected without enabling it or weakening citation validation.

Reader-14 bounded fact completion later raised the fresh 32-case VIMQA run to
citation-free F1 **0.9062**, **32/32** answered and source hit@10 **1.0**, with
p95 **15.80 s**. Model-assisted review marked **26/32** correct and returned five
judge errors; the remaining explicit error was the AIDS definition selection.
`fast=3` regressed to **0.8371** and was rejected. A HotpotQA `seed_limit=12`
experiment was also rejected: planner F1 fell to **0.8048** and p95 reached
**38.25 s**, so the previous `seed_limit=8` profile remains in use. These results
improve the development benchmarks but do not certify semantic production quality.

After freezing reader-14, a one-time evaluation used the separate UIT-ViQuAD2.0
validation split: 160 cases across 19 titles, with the 480 development questions
excluded. No threshold or heuristic was tuned on this split. Citation-free lexical
F1 was **0.8781**, positive answered **122/128**, negative abstention **25/32**,
latency p50 **4.76 s**, p95 **16.64 s** and maximum **46.04 s**; availability was
**160/160**. Model-assisted review judged 112 positive answers, with 10 judge
errors: requested facts were correct in **105/128** cases and incorrect in seven;
there were three cases with unsupported additions and none with contradicted
additions. This is diagnostic rather than independent human annotation. Five of
the six positive abstentions already had the correct answer in the prompt, so
answerability calibration remains a blocker. At least five of the seven answered
negatives contain a direct answer in their scoped passages; these passage-scoped
negative labels must be audited rather than forced into abstention. The lexical
score, semantic coverage and latency tail show that the pipeline has **not met
production quality**. This split remains evaluation-only and must not become a
new tuning set.

A later development-only source-bound operator resolves bare-abbreviation
questions through an explicit quoted alias in an authorized passage, without an
entity-specific keyword list. Fresh 32-case VIMQA E2E measured citation-free F1
**0.8950**, **32/32** answered, source hit@10 **1.0** and p95 **22.06 s**. The AIDS
case improved from F1 **0.2174** to **0.8571** and its model-assisted review
confirmed full semantic coverage with no unsupported or contradicted claims.
However, the independent structured-generation Sherman case changed from the
correct `không` to the incorrect `đúng` between runs. No full semantic rerun was
performed, so this run neither establishes a new semantic total nor meets the
release target. The untouched validation split was not used for this change.
Stricter boolean validation subsequently rejected affirmative answers whose
geographic entity type was not supported by the selected quotes, and the repair
prompt now forbids relabeling types merely to preserve `yes`. Boolean localization
also shortens an explicit leading polarity followed by punctuation without
interpreting an availability statement as a negative answer. Three independent
Sherman runs all returned `không` with F1 **1.0**. A fresh full VIMQA run then
measured citation-free F1 **0.9262**, **32/32** answered, source hit@10 **1.0** and
p95 **9.60 s**. Model-assisted review of that same artifact judged all **32/32**
answers correct with no judge errors. These are development results on a small,
familiar set, not independent human evaluation or a production release gate for
the combined pipeline. The untouched validation split remains unused for tuning.
A bounded identity-completion rule now selects a fuller role only when the short
identity is already confident, the candidate preserves that identity, and their
margins differ by at most one. Full 160-case direct confirmation measured
citation-free F1 **0.8711**, **127/128** positive answers, **30/32** negative
abstentions and p95 **4.72 s**. Jean Flori improved from **0.4615** to **1.0**;
that accounts for approximately **0.0042** of the aggregate F1 gain. Two
structured-generation answers also changed outside this route, so they are not
attributed to identity completion. Direct confirmation remains below the **0.9**
target and the untouched validation split remains evaluation-only.
A subsequent source-bound characteristic completion preserves an immediately
adjacent `mà không`/`mà chỉ` qualifier without appending the next clause. Its
intended case improved from F1 **0.5714** to **1.0**. The combined fresh
confirmation run measured **0.8685**, **127/128** positive answers, **30/32**
negative abstentions and p95 **4.95 s**. Three structured-generation answers
outside this route changed between runs, including one previously correct answer
that became longer and lost lexical F1. The aggregate decrease from the identity
run therefore must not be attributed to the qualifier rule, but it also means the
lexical total remains unstable. Multi-turn and VIMQA development contain no query
in this qualifier route. Direct confirmation remains below the release target.
A full 14-passage ablation on 11 remaining development error cases took
**14.71–31.34 s per case** and moved only three additional cases to F1 **1.0**.
It did not repair the generic-versus-specialized dish selection or several other
high-margin selection errors. Full-pool reading therefore remains disabled rather
than being traded for an unacceptable latency tail.

The answer stage now probes Vi-MRC before heuristic structured synthesis only for
a single-retrieval, non-boolean, non-conversational query with no planning
requirement. Planned relation chains, boolean questions, age comparisons and
deterministic alias operators keep their existing routes. A confident probe
uses the existing retry threshold; otherwise structured generation remains the
fallback. Full direct E2E measured citation-free F1 **0.8783** on third and
**0.8832** on confirmation, with **123/128** and **127/128** positive answers,
**27/32** and **30/32** negative abstentions, and p95 **11.59 s** and **10.01 s**
respectively. Nine cases that switched to `vi_mrc:direct_extractive_first`
reached F1 **1.0**. A negative still using generation changed from abstention to
an answer on third, and a structured answer outside the new route changed on
confirmation, so generation variance has not disappeared. Sherman remained on
structured synthesis and returned `không` with F1 **1.0**. Both direct splits are
below the **0.9** target and their latency tails do not establish an improved
production SLO. No untouched validation case was used for this routing change.

After freezing the combined changes, a final evaluation-only rerun on the same
untouched 160-case validation split measured citation-free F1 **0.8777**,
**122/128** positive answers, **25/32** negative abstentions, latency p50
**4.80 s**, p95 **9.65 s** and maximum **45.55 s**, with **160/160** availability.
No case required hosted generation in this run, so the development improvement
from extractive-first routing did not transfer to this direct split. Model-assisted
review judged 111 positive answers and returned 11 judge errors: **107/128**
answers were semantically correct (**107/122** among answered cases), four were
incorrect, and two had unsupported additions. There were no contradicted
additions. This is not independent human annotation. No implementation or
threshold was changed after inspecting this final validation result; the split
remains evaluation-only and the combined pipeline is not production quality.

A later performance-only change reuses the full candidate lists from the fast
pass during adaptive retries, scoped to one request with no cross-user cache.
The initial single-span cache was rejected by A/B mismatches and replaced with
per-passage span lists. Six real retry cases then retained identical answers,
statuses and F1 while total reader time fell from **71.17 s** to **52.26 s**
(about **26.6%**); their p95 fell from **14.79 s** to **12.03 s**. Full
160-case confirmation preserved every answer and the exact F1 **0.883205**.
This is a bounded retry optimization, not a whole-pipeline SLO claim. The routing
guard now also excludes explicit work-ordinal, team-nickname and award-count
composition targets so a planner's direct decision cannot select an intermediate
fact instead of the requested composed answer. VIMQA retained F1 **0.9262** and
**32/32** answers. Full third retained the exact F1 **0.878344**, and multi-turn
retained all 32 answers with F1 **0.774355**. One third negative that still used
generation changed from an answer to abstention, bringing negative abstention to
**28/32**. Their p95 values were **9.74 s** and **6.57 s**, respectively; these
runs do not establish a general latency SLO. The untouched validation split was
not rerun or used to tune these performance and routing fixes.

List-location intent now also accepts accentless `danh sach`/`o dau`, using the
same source-cue and overlap validation as the accented route. Adaptive retry no
longer discards a validated lexical-source answer merely because its synthetic
margin is below the MRC retry threshold; other low-margin routes still retry.
A real reader replay of the full accentless question returned the exact list
location with F1 **1.0** in one **0.73 s** fast pass. The separate retry control
also did not regress. A fresh 32-case multi-turn run preserved every answer and
F1 **0.774355**, with p95 **3.97 s**. These robustness checks do not rerun or
change the untouched validation protocol.
The abbreviation-alias route applies the same folded intent matching while
preserving the original uppercase term. A real `AIDS la gi` replay returned the
exact full syndrome name with F1 **0.8571** in one **0.40 s** fast pass; the
existing accented alias controls remain unchanged. The English form `What is
AIDS?` resolves through the same explicit source alias and also reaches F1
**0.8571** in one **0.41 s** fast pass.
Accentless boolean intent is also folded through the planning and synthesis
gates and `is_boolean_query`. Reasoned lookup no longer replaces boolean polarity
with a fact object, and a non-polarity entity label fails validation instead of
being returned as an answer. A full accentless Sherman replay returned `không`
with a source citation through structured synthesis. A subsequent full VIMQA run
measured F1 **0.9137** with **31/32** answers: one count case failed during hosted
generation before a raw answer existed, then passed with F1 **1.0** when retried
independently. The full-run failure remains evidence of generation/provider
variance rather than being hidden by the retry. These checks do not rerun the
untouched validation split or establish production stability.
A later full direct regression retained the exact F1 **0.878344** on third and
measured **0.886959** on confirmation, with **123/128** and **127/128** positive
answers, **28/32** and **30/32** negative abstentions, and p95 **3.86 s** and
**3.53 s**, respectively. Third preserved every answer. Confirmation had two
changes: one structured-generation answer improved independently, and the known
lexical-retry control improved from **0.1081** to **0.16** but remained a wrong
answer. The confirmation increase is therefore not attributed wholly to the retry
guard. These runs do not change the untouched-validation conclusion.

A separate pilot of the model author's sum-features inference used the same
checkpoint and adapted head with regex word splitting because NLTK is not
installed. It rescued the generic dish and brain examples but was inconsistent on
the other error cases, including piano, tea lists, Putin and the algae qualifier.
It is not integrated into the reader; this was an approximation pilot, not a
byte-exact replay of the author's NLTK inference or a production improvement.

An accent-restoration experiment on 64 development questions removed all accents
and then restored them. Claví recovered **55/64** exact originals, while the
second token-classification model recovered **25/64**. The failures changed
meaning, including `mấy → máy`, `đồ điện → đồ diễn`, `độ dài → đỏ dài` and
`tiền đề → tiền để`. A two-model agreement check did not provide a safe
normalization guard. `What is AIDS?` remained unchanged and Claví restored the
Vietnamese RAG questions correctly in the initial smoke examples, but those are
insufficient for unconditional use. No accent-restoration normalizer is enabled;
surface-specific rules must not be added from these failures. The original user
query remains preferable when restoration confidence cannot be established.
A follow-up confidence audit found no transferable safe threshold: a minimum
per-character confidence of **0.999** accepted only four multi-turn questions and
zero VIMQA questions. At **0.95**, accepted-restoration accuracy was **95.35%**
on multi-turn and **91.30%** on VIMQA. Therefore confidence gating is also
disabled rather than tuned until it appears to work on one split.
A final LLM-based accent-restoration pilot on the hard cases was also rejected:
only **5/13** outputs matched the originals, with hallucinations such as `trang chủ
của triêu đại Âu Âu`, `phong trù`, `bánh nhạc` and `sang lên lọt mây`. Hosted LLM
normalization therefore has unacceptable semantic risk and higher latency; it is
not part of the pipeline.

A non-LLM real-word correction pilot then tested weighted Vietnamese edit
distance, corpus vocabulary, soft bigram support and combinations of at most two
edits. On four actual restoration errors, the existing hybrid retrieval already
put the gold source in every prompt; correcting `tiền để` to `tiền đề` improved
its dense-source rank, but did not establish an end-to-end answer improvement.
Cost-pruned beams discarded valid candidates before evidence scoring. Ranking
whole-query variants by raw BM25 was unsafe: it preferred changes such as `gia
dụng → gia dùng` and `tiền để khách quan → tiền đế khách quen`, and still missed
the intended two-edit combinations. Keeping the original query is necessary but
does not make the corrected candidates safe. These implementations add seconds
of local scoring without a validated precision guard, so no spelling corrector
is enabled and no untouched-validation evaluation was used for this pilot.

A multi-turn error audit separated label noise from a reader retry bug. The
`1191` reference for the England social-insurance date conflicts with the cited
source's exact `Anh: 1991`; the pipeline must not learn that transcription. In
the vehicle-insurance case, the fast reader accepted a source-backed answer but
the bounded lexical retry selected a different passage subset and converted the
result to abstention. `answer_adaptive` now retains the earlier accepted answer
when a retry abstains, without relaxing the null threshold. The regression suite
passed **194 tests with four skips**, and the RAG tool suite passed **31 tests**.
A real-model replay of all 28 multi-turn cases routed through `vi_mrc` changed
the target case from abstention to answered with citation-free F1 **0.1837**.
An apparent second difference came from replaying the original short query
instead of the pipeline's resolved query; it was not a code regression. The new
answer remains only a partial answer to the target question. A separate
14-passage deep retry took **13.20 s** and still selected an incomplete span
from S2 instead of the gold span at S13; deep retry and null-threshold
relaxation remain disabled.

The diagnostic harness now exposes bounded provider timeout/retry options and
initialization/case progress logs while preserving its previous defaults. Two
aborted attempts had mistakenly omitted `--limit 32`, loading **3446 cases** and
**7890 queries**; they were not evidence of a provider outage. The correct fresh
32-case full E2E completed with no generation failures. It measured **32/32**
answers, citation-free F1 **0.780095** versus **0.774355**, p50 **0.858 s** and
p95 **1.267 s**, using a 30-second provider timeout and one retry. Only the
target answer changed content; other differences were citations or line
endings. The small lexical gain does not establish semantic production quality,
and the untouched validation split remains unused.

A follow-up probe of the target case found that the reader's best raw S13
candidate was only the gold answer's suffix, with null margin **−9.52**, versus
**+2.43** for the selected S3 span. Reading more passages or lowering the null
threshold therefore does not address the error. The unqualified question asks
about vehicle physical-damage insurance, while the reference comes from a
compulsory third-party liability section. The existing question-focused
synthesis prompt, run once on the same evidence, answered from S1 and S3 about
physical damage, accidents, theft and legal liability rather than selecting
S13. This makes the reference under-specified for the standalone query; it is
not safe to force S13 merely to improve lexical F1. No production rule was
added for this case.

A HotpotQA latency audit found that the compound-query gate counted a WH word
and an auxiliary in the same clause as two independent fact cues. The gate now
counts at most one cue per conjunction-separated clause and recognizes an
English auxiliary only at the start of an independent clause. This changed only
the single-entity Aladin question among the 12 development cases. Its planner
route changed from decompose to direct, retained F1 **1.0**, and reduced latency
from **11.89 s** to **5.26 s**. WH-multi-fact and boolean-multi-clause controls
remain covered by tests; the full suites passed **194 tests with four skips**
and **31 tool tests**. The complete 12-case A/B was not clean enough to claim an
aggregate quality result: direct and planner each had two generation failures,
and one planner case returned an empty synthesis. Their low aggregate scores
and latency tails are retained rather than replaced with retries. A comparison
of the old and new gate over all **32 VIMQA development questions** found no
changed planner decision, so the fix introduces no new VIMQA route requiring a
repeat run. This is a targeted routing improvement, not production stability
evidence.

A boolean validation audit reproduced `reasoned_boolean_entity_type_conflict`
with the real Local H and For Against quotes. The geography guard had required
an explicit `country`/`nước` cue near every repeated geographic label, even when
the quotes showed no type ambiguity. It now applies that per-quote requirement
only when the surrounding quotes actually indicate multiple geographic types
for the same label. The New York city/state conflict controls still fail closed,
while the shared-country case passes. The complete suites passed **195 tests
with four skips** and **31 tool tests**. A fresh real E2E for Local H and For
Against answered `yes [S1] [S2]` in **4.26 s**, with no repair or generation
failure. This targeted result does not replace the failed 12-case aggregate or
establish production stability; untouched validation remains unused.

A fresh full 160-case direct-confirmation regression on the combined changes
preserved every answer and status from the latest confirmation artifact:
citation-free F1 **0.886959**, **127/128** positive answers, **30/32** negative
abstentions, no generation failures and no provider usage. Latency was p50
**1.916 s**, p95 **3.333 s** and max **10.646 s**. This confirms no direct
regression on that development split, not the production target. The two
answered negatives were not used for tuning: the angiosperm source explicitly
says it diversified rapidly in the Cretaceous despite `answerable=false`; the
other source contains a reason sentence but the reader selected a nearby count
sentence instead. These require source/semantic review rather than forcing
abstention to improve the negative metric.

The matching full third-split regression also preserved all **160** answers and
statuses: F1 **0.878344**, **123/128** positive answers, **27/32** negative
abstentions, p50 **1.867 s**, p95 **4.204 s**, max **11.026 s**, and no
generation failures. No case used `preserved_first_answer`. The confirmation
and third checks therefore show that the new retry guard is inactive on these
direct development cases rather than trading answer quality or abstention for
its multi-turn fix.

A fresh full 32-case VIMQA development run measured citation-free F1
**0.894951**, **31/32** answers, supporting-source hit@10 **1.0**, p50
**0.374 s** and p95 **14.537 s**. Two former errors became fully correct:
Pennyroyal Tea's album ordinal changed from `thứ chín` to `ba`, and The Chicks'
nickname changed from `Manchester United` to `Quỷ Đỏ`. The remaining failure
was the Sherman geography question. Its generated affirmative answer assigned
`New York` the city type without source support; the validator correctly
rejected it as an entity-type conflict. This differs from the Local H false
rejection and must not be converted into a benchmark-friendly `không` merely
because the reference is negative. No aggregate production claim or retry
replacement is made. The model-assisted semantic review judged all **31/31**
answered cases correct. Five initial judge calls failed only because of HTTP
429; a separately recorded supplemental retry completed all five as correct,
while preserving the original error artifacts. The Sherman generation failure
remains uncounted as correct. This review is model-assisted rather than
independent human annotation, and neither it nor the lexical score establishes
availability or latency production readiness.

After the development fixes were frozen, one new one-shot run used the separate
160-case untouched validation split without any subsequent threshold or rule
tuning. It measured citation-free F1 **0.877723**, **122/128** positive
answers, **26/32** negative abstentions, p50 **4.321 s**, p95 **9.659 s** and
max **37.437 s**, with no generation failures or provider usage. F1 was
identical to the preceding untouched run; negative abstention improved from 25
to 26, but no case used `preserved_first_answer`, so that change is not
attributed to the retry guard. The frozen relevant-patch SHA-256 was
`1683cf212ab0d691283ee05ca21d858f69cd90e9e3b562340e5a7f282c36fa4d`.
This split was not used for further optimization. Its score, six positive
abstentions, six answered negatives and latency tail remain below the requested
production quality.

A subsequent development-only A/B replaced the Ultra answer synthesizer with
Lightning while keeping the reader and retrieval unchanged. Planner p95 fell to
**6.02 s**, but citation-free F1 was only **0.5783** with **11/12** answers. It
introduced factual errors including `Animorphs → The Hork-Bajir Chronicles`,
capacity answers `4,000`/`5,200` instead of `3,677`, and a wrong government
position answer. Ultra remains the answer generator; Lightning is rejected for
this role and was never evaluated on untouched validation.

The repeated full Ultra development baseline after the validator fixes produced
**11/12** planner answers with citation-free F1 **0.821429** and p95
**26.56 s**. Eleven answers retained the substantive content of the earlier
correct baseline. The arena capacity case returned `operation=none` and no facts
despite a previously correct direct answer, making its missing score and latency
tail explicit rather than replacing them with a retry. This remains generation
and routing variance, not a clean production baseline.

The arena follow-up showed that its planner asked for the team's location rather
than its home arena and then emitted malformed planner JSON (`continue_planning`
had the wrong type). Planned evidence therefore lost the capacity source. A
separate instrumented replay confirmed that original-evidence synthesis fallback
was attempted and returned the correct `3,677 [S1] [S6]` in **11.46 s**. This
proves the fallback can recover the case but does not replace the failed full-run
artifact: its original fallback also failed to produce a valid answer there.
The remaining problem is generation variance, not a deterministic missing
fallback branch. No arena-specific operator was added.

Original-evidence fallback failures now add `original_evidence_fallback_error` to
the answer-strategy trace when no valid answer is recovered. It records either
`insufficient_evidence` or the sanitized exception class, never the provider
error text or prompt. This changes observability only, not answer status or
validation. The regression suites passed **195 tests with four skips** and
**31 tool tests**, including explicit insufficient and `ValueError` fallback
cases. Untouched validation was not rerun for this trace-only change.

A generic-span-budget hypothesis tested `max_answer_tokens=96` on the full direct
confirmation development split instead of special-casing a truncated list. It
was rejected: F1 fell from **0.886959** to **0.883621**, p95 increased from
**3.33 s** to **7.21 s**, and both changed answers became less precise by adding
unrequested sentences. Negative abstention stayed **30/32** and no generation
failed, but there was no compensating quality gain. The default remains 64;
there was no third-split or untouched follow-up for this rejected value.

A real-user-query pilot then tested character-n-gram/weighted-edit lexical
expansion without selecting a rewritten query. Across clean, accentless and
real-word variants, it fixed **zero** hit@10 cases and caused prompt regressions,
so it was not integrated. A correct four-case real-word E2E then isolated one
actual failure: `Tiền để khách quan…` had the gold source in the prompt but the
proposition gate recognized only the exact accented `tiền đề`. The gate and its
source-cue comparison now use a folded representation, including `đ → d`, while
retrieval, original text, citations and null thresholds remain unchanged. A
quantity-answer control prevents accepting a nonnumeric answer for money or
amount questions. The full suites passed **196 tests with four skips** and
**31 tool tests**. All four real-word cases answered after the fix, with the
other three unchanged and `Tiền để…` moving from abstention to a source-bound
answer. Full 32-case multi-turn and 160-case direct-confirmation regressions
preserved every answer and status, with **32/32** and **127/128** answers and
**30/32** negative abstentions respectively. The direct third regression also
preserved all **160** answers and statuses, with F1 **0.878344**, **123/128**
positive answers and **27/32** negative abstentions; its provider-latency tail
was slower and is reported separately from answer equality. This is a narrow
validation fix, not evidence of general spelling correction or a new untouched
result.

Source-alias resolution no longer requires the query abbreviation to be
uppercase. The match still requires an exact quoted source alias and remains
case-insensitive; it does not infer an abbreviation from corpus similarity.
Unit suites passed **196 tests with four skips** and **31 tool tests**. A real
reader run answered both `aids la gi` and `What is aids?` with the exact source
label `hội chứng suy giảm miễn dịch mắc phải`. The subsequent full direct
confirmation regression preserved all **160** answers and statuses, with F1
**0.886959** and **30/32** negative abstentions. `What is unknown?` did not use
the alias route, although the model could still answer from another definition
route, so it is not an abstention control. This supports lowercase aliases, not
arbitrary Vietnamese abbreviations or free-form code-switching; untouched
validation was not rerun.

A systematic lowercase evaluation used all 15 development questions containing
acronyms or Roman numerals. Fourteen answers were preserved, but `Edward ii`
selected another event even though the correct source was first in the prompt:
the wrong span had margin **18.68**, while the correct span existed at **16.19**.
The reader now has an identifier-alignment tie-break for case-insensitive
Roman-numeric/alphanumeric query phrases, restricted to alternatives above the
same null threshold. It rewrites neither query nor evidence and cannot lower
abstention. Tests passed **197 with four skips** and **31 tool tests**. The fixed
case reached F1 **1.0** from **0.0784**, the other lowercase cases stayed
unchanged, and the full direct-confirmation regression preserved all **160**
answers and statuses with **30/32** negative abstentions. The full direct third
regression preserved aggregate F1 **0.878344** and **27/32** negative
abstentions but changed one negative answer from `tỉnh Đắk Lắk` to `quận Khánh
Dương`. That case used `generator:structured_synthesis`, which bypasses the
identifier-aware MRC selector, so the difference is generation variance rather
than evidence of a guard regression. Aggregate equality alone is not treated as
proof of safety. The subsequent full VIMQA run preserved every answer text and
status, with F1 **0.894951** and **31/32** answers. Only three citation/route
choices changed through generation fallback, without changing answer content;
these are not attributed to identifier selection. Untouched validation was not
rerun.

A separate abbreviation evaluation transformed every matching development
question with `hoạt động → hđ`, `như thế nào → ntn` and `không → ko`, covering
**41 cases** and preserving every status. Third had **22/23** identical answers
and one answer missing only the leading `là`; confirmation had **15/18**
identical answers, two citation-only differences and one longer source prefix.
Positive answered stayed **17/17** and **13/13**, with negative abstentions
**5/6** and **5/5**. The existing hybrid pipeline therefore handles these three
abbreviations on the available development evidence without a new dictionary.
This does not establish arbitrary shorthand support, and untouched validation
was not used.

A later independent validation was built deterministically from the frozen
ViQuAD validation rows with **160 new question IDs** disjoint from **800** prior
cases. Context overlap was allowed because the fully disjoint-context pool had
only 86 positives; this limitation is explicit and no novelty is claimed. The
complete frozen validation corpus was reused. One one-shot latest-code run
measured citation-free F1 **0.819759**, **124/128** positive answers, only
**18/32** negative abstentions, p50 **1.816 s**, p95 **6.161 s** and max
**14.335 s**, with no generation failures. Four positives abstained and 14
negatives were answered. The relevant frozen patch SHA-256 was
`6a96fe1b8cf4fc9d5624faf70b2910c771bb99f23d906d108e04a27e41cc0c01`.
This is a failed production gate and shows that the earlier development results
do not generalize sufficiently. No rule, threshold, prompt or model was changed
from this split, and no per-case tuning was performed.

An architecture review then tested the existing `ClaimVerifier` rather than
adding more query-specific guards. On the same 32 development cases, baseline
answered **22/23** positives with F1 **0.847220**; verifier-enabled answered
**19/23** with F1 **0.796529**, while negative abstention remained **9/9**.
It rejected two clearly wrong answers but also rejected a fully correct answer
whose model judgment was `question_match=yes` with `insufficient_evidence`.
The extra review averaged **2.82 s** per checked answer and had a **21.62 s**
tail. The verifier is therefore not enabled: model-assisted semantic review is
not independent proof, and a single judge cannot replace a calibrated,
fail-closed answerability policy. The local-scorer review also found no ready
alternative: the previous mDeBERTa NLI candidate-selection pilot reduced F1 from
**0.3478** to **0.2302** on 16 cases, while the retrieval cross-encoder exposes
only an uncalibrated relevance logit rather than answerability evidence. These
rejected paths are not reopened as a new abstention gate.

A conformal-risk pilot then used only `reader_margin`, with a predeclared 10%
one-sided Clopper–Pearson error bound at 95% confidence. Calibration on direct
third selected margin **25.6969**, but retained only **4/160** answers; the
frozen threshold retained **1/160** on confirmation. Zero accepted-answer errors
under such tiny coverage is not useful production behavior. Null margin alone
therefore fails as a practical calibrated abstention score. The independent
validation split was not used for calibration or threshold selection.

A follow-up diagnostic evaluated answer overlap, source overlap, adjacent-phrase
support and passage rank under the same risk bound. Source overlap and passage
rank had no viable threshold. Answer overlap retained only **13/160** answers
with three errors on confirmation; phrase support retained **3/160**. These
single-feature results do not justify inventing a weighted combination on the
same development data, and no independent validation was used.

A fixed logistic calibration with five signals, class balancing, L2 and a fixed
0.5 probability threshold was then trained only on direct third. Confirmation
negative abstention reached **32/32**, but positive coverage fell to **91/128**
and F1 to **0.652989**. It failed the predeclared viability gate, so the model
was rejected without evaluating or retuning it on independent validation. This
is not a production answerability model.

The NIM adapter now supports opt-in streaming while preserving non-streaming as
the default. It concatenates deltas before normal response validation, records
TTFT from the first content chunk and never exposes a partial answer. A truncated
HTTP error body is also treated as a retryable network failure instead of escaping
the retry loop; the adapter test covers this path. Unit suites
passed **198 tests with four skips** and **32 tool tests**. A real provider smoke
request returned valid JSON with TTFT **0.588 s**. A separate two-case external
E2E measured TTFT p50 **3.134 s** and p95 **3.135 s**; both statuses stayed
answered, while one answer changed through the generation route and cannot be
attributed specifically to streaming. Negative-only summary handling now returns
null F1 rather than throwing on empty positive sets. These measurements do not
establish a full-latency SLO or semantic improvement.

A full 12-case HotpotQA streaming run then measured all 12 TTFT values. Planner
TTFT p50/p95 was **5.488/7.431 s**, essentially equal to total generation time
**5.488/7.434 s**; direct showed the same pattern. The first content chunk only
arrived near completion for these structured requests, so streaming did not
improve perceived latency. Planner answered **12/12** with F1 **0.880952** and
no generation failure. Arena recovered in this run, while another answer differed
only by citation and Corliss wording; these are not attributed to streaming.
Streaming is useful for telemetry, not a demonstrated latency optimization.

Provider logprobs were also checked as a possible answerability signal. The API
returned valid token logprobs, but both evaluated outputs were correct in that
run and their mean logprobs were similar (**−0.02225** and **−0.02529**). There
was no wrong sample to justify a confidence threshold, so logprobs are not used
as semantic evidence or an abstention gate.

The current Vietnamese retrieval preset was also checked on all 364 development
queries (316 positive, 48 scoped negatives). The accent-gated passage fallback
raised positive prompt coverage from **307/316** to **309/316** and evidence
recall from **0.9810** to **0.9922** in a local retrieval-only replay; accented
cohorts stayed unchanged. Retrieval latency in that replay was p50 **0.323 s**
and p95 **0.870 s**. This is a packing/retrieval diagnostic, not semantic answer
accuracy. The 32-case reasoning E2E remains the release gate because planner
decomposition can recover facts that a single retrieval pass does not expose.
Passage packing also has a generic safety guard: when it would remove support
for a validated query facet, the retriever reuses the same authorized seeds with
the conservative chunk pack and records `fallback_chunks_missing_facets` in the
trace. This guard is independent of dataset IDs or reference answers.

As a historical pre-change generalization check, the first 32 multipart cases
from the separate development suite reached
retrieval recall@10 **1.0**, prompt evidence recall **1.0**, and **32/32**
complete prompts with no budget drops. Its CPU/NIM latency was p50 **4.37 s**
and p95 **33.50 s**; that tail is an external model-service outlier and is not
an acceptable production SLO by itself.

For an additional diagnostic, the post-route strict model-assisted review of
the 32 multi-turn answers marked **27/32** overall correct, returned **3** judge
errors, and marked **2** incorrect. One incorrect case is a known
source/reference year mismatch. The other is the under-specified standalone
vehicle-insurance question above; its third-party-liability reference should not
be treated as the unique answer to the broader physical-damage question. This
is not independent human annotation; it is useful for triage only, not a
production gate.

Do not promote the whole pipeline on the direct score alone. A release also
needs a fresh confirmation split, human semantic completeness/over-answer review,
negative-abstention review, p95/p99 latency and cost SLOs, and a complete
per-file model manifest. Multi-hop and reasoning remain experimental until their
own held-out end-to-end scores reach the release target.

The older `indexing.load_corpus()` entry point remains a compatibility wrapper
for prototype callers. New pipeline composition uses the retrieval boundary.

The AI Service described by TASK-018 owns the deployable conversation/Tutor
boundary and consumes this subsystem. Core and Document remain the authorities
for class access and active source grants; retrieval must fail closed when either
dependency cannot verify access.

See [the proposed pipeline and ownership](../../docs/architect/ai/RAG_PIPELINE_PROPOSAL.md)
for offline indexing, online query flow, contracts, stage metrics and migration
order.

## Local data-engineering stack

The existing immutable corpus builder can now persist and restore bundles through
S3-compatible storage and PostgreSQL metadata. `storage/s3.py` is provider-neutral;
local Compose uses RustFS because anonymous MinIO community images are no longer
a reliable bootstrap dependency. No retrieval algorithm is changed by these
adapters.

```text
build_corpus()
  -> S3CorpusStore.upload()          # immutable objects, root manifest last
  -> PostgreSQL VERIFIED indexing run
  -> S3CorpusStore.download()
  -> load_index_bundle()/load_retriever()
```

Install the additional data-plane dependencies in a development environment:

```bash
python -m pip install -r services/rag/requirements-data-dev.txt
```

For a clean local Compose environment:

```bash
docker compose up -d db rustfs
docker compose run --rm document-migrate
docker compose run --rm rag-migrate
docker compose run --rm rustfs-init
```

The PostgreSQL init script creates separate `rag_document` and `rag_ai` roles on
a fresh database volume. For a pre-existing `pgdata` volume, run the init script
once inside the `db` container with both roles' usernames and passwords set.
Document migrations use schema `document`, AI migrations use schema `ai`, and
neither inspects Core's schema.

For host-run migrations, use the mapped database port rather than the Compose
hostname:

```bash
export RAG_DATABASE_URL='postgresql+psycopg://rag_ai:change-me-ai-local-only@localhost:5432/rag_course'
cd services/rag
python -m alembic upgrade head
```

Local-only example credentials live in `.env.example`; replace them outside
local development. The object API is at `http://localhost:9000`, with the
RustFS console on port `9001` by default.

Data-plane unit tests use deterministic encoders and an in-memory S3 fake while
running the real corpus builder and loader:

```bash
python -m pytest -q \
  services/rag/tests/test_data_artifact_store.py \
  services/rag/tests/test_persistent_corpus.py \
  services/rag/tests/test_indexing_metadata.py
```

PostgreSQL and S3 conformance tests are opt-in. They require a migrated,
disposable test database and a disposable bucket through
`RAG_TEST_DATABASE_URL` and `RAG_TEST_S3_*`; they are skipped without those
settings. Do not point them at production.

## Durable worker runtime

Start the local API and its dependencies with `docker compose up -d --build rag-api`.
The API listens on `http://localhost:8010` and manages ingestion through PostgreSQL
jobs rather than running OCR or indexing inside the HTTP request. It exposes upload
job creation, job status/retry, lineage, soft delete/restore, readiness and metrics
under `/v1`, `/health`, `/metrics` and `/metrics.prom`. Upload job creation accepts
an existing `source_key` in the local S3 bucket; binary upload remains the storage
pipeline's responsibility.

Send `X-Internal-Token` for operational endpoints. This is a local service-to-service
token, not end-user authorization: Core and Document still have to verify class and
source grants before these operations are exposed to users. The default runtime uses
`DeterministicTestEncoder` for infrastructure verification and marks its generation
`semantic_quality: false`; it is not a production embedding configuration.

Workers renew leases, apply bounded retry/backoff, reclaim expired leases and stop
gracefully. Reconciliation runs periodically rather than on every queue poll. JSON
logs contain job/document/version/worker identifiers and bounded errors, not raw document
content. Prometheus and Grafana are optional exporters/dashboards for these existing
metrics, not prerequisites for the worker. Qdrant is a derived index; PostgreSQL
remains the authority for retrieval generations and Document publication.

For reconciliation, run without `--apply` first:

```bash
python -m services.rag.ingestion.reconcile_cli --grace-hours 24
```

Only when the report is understood should an operator use `--apply`. Objects
outside `documents/` and `ai/corpora/` are never cleanup candidates. Set
`QDRANT_URL=http://localhost:6333` to include Qdrant in integration tests.


## Recovery and security operations

`document-migrate` and `rag-migrate` use `*_MIGRATION_DATABASE_URL`. The API and
workers use separate runtime roles created by `security-init`; they cannot perform
DDL or read the other service schema. `operation_audit` is append-only to runtime
roles and records allowlisted operational metadata without source keys or text.

Non-local API callers use distinct `RAG_API_READ_TOKEN`, `RAG_API_WRITE_TOKEN` and
`RAG_API_ADMIN_TOKEN` values. Their `*_PREVIOUS` variants permit bounded rotation,
and all can be supplied as mounted `*_FILE` secrets. Raw input objects must use
`uploads/{tenant_id}/...`. These controls supplement rather than replace Core's
user/class authorization or storage-provider IAM.

Use the separate `rag-backup` operator image for a checksummed PostgreSQL and object
backup. See [the recovery and security runbook](../../docs/architect/ai/RAG_RECOVERY_SECURITY_RUNBOOK.md)
for disposable-target restore, Qdrant rebuild and incident procedures:

```bash
docker compose --profile ops run --rm rag-backup
```

The test image contains its development dependencies at build time, so tests still
run on the internal data network without Internet access:

```bash
docker compose --profile test build rag-test
docker compose stop rag-api
docker compose --profile test run --rm rag-test python -m pytest -q -m integration
docker compose up -d rag-api
```

Use only disposable test data. Stop the real API before queue tests so two runtimes
cannot claim the same jobs. RPO/RTO, off-site copies, retention/legal hold, storage
IAM and server-side RustFS/Qdrant TLS remain deployment or policy decisions; local
passing tests do not approve them.


## Operating model and rollout

The runtime exposes `/alerts`, Prometheus gauges/counters/stage durations and JSON
trace spans. Optional Prometheus/Grafana provisioning is under
`services/rag/docker/`; start those two services only after the API is healthy.
`compose.staging.yaml` isolates a staging project with separate ports, volumes,
buckets and scoped credentials.

See [the operating and rollout runbook](../../docs/architect/ai/RAG_OPERATING_ROLLOUT_RUNBOOK.md)
for the measured one/two-worker baseline, load CLI, retry/review/manual fencing,
shadow/canary/expand/parity/switch/contract/rollback steps and scale boundaries.
Local Compose defaults to two workers from that measurement; this is not a production
capacity claim or permission to enable automatic scaling.
