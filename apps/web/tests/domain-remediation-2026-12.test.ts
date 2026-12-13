import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import test from 'node:test';
import { createLiveAi } from '../src/lib/data/live-ai';
import { createLiveAssessment } from '../src/lib/data/live-assessment';
import { createLiveCore } from '../src/lib/data/live-core';
import { createLiveExamStudio } from '../src/lib/data/live-exam-studio';
import { createLiveIdentitySession } from '../src/lib/data/live-identity';
import { createLiveLearning } from '../src/lib/data/live-learning';
import { createLivePracticeAuthoring, practiceQuestion } from '../src/lib/data/live-practice-authoring';
import { editorQuestion, encodeQuestion } from '../src/lib/data/assessment-wire';
import { isAnswerComplete } from '../src/features/learning/lib/save-controller';

const classId = randomUUID();
const conversationId = randomUUID();
const messageId = randomUUID();
const jobId = randomUUID();
const draftId = randomUUID();
const documentId = randomUUID();
const documentVersionId = randomUUID();
const assessmentId = randomUUID();
const practiceId = randomUUID();
const attemptId = randomUUID();
const versionId = randomUUID();
const userId = randomUUID();
const schoolId = randomUUID();
const sourceId = 'src-remediation-1';
const now = new Date().toISOString();
const web = 'https://web.example';

function makeHarness(replies: Record<string, (req: Request) => Response | Promise<Response>>, roles = ['STUDENT']) {
  const calls: string[] = [];
  const fetcher: typeof fetch = async (input, init) => {
    const request = new Request(new URL(String(input), web), init);
    const { pathname } = new URL(request.url);
    const key = `${request.method} ${pathname}`;
    calls.push(key);
    if (['/api/v1/auth/refresh', '/api/v1/auth/login'].includes(pathname)) {
      return Response.json({ access_token: 'test-token', token_type: 'bearer', expires_in: 60 });
    }
    if (pathname === '/api/v1/auth/logout') return new Response(null, { status: 204 });
    if (pathname === '/api/v1/users/me') {
      return Response.json({ id: userId, school_id: schoolId, roles, status: 'ACTIVE', display_name: 'GV', username: 'gv', email: null });
    }
    if (pathname === `/api/v1/classes/${classId}`) {
      return Response.json({
        id: classId, name: 'Vật lí 10', grade_level: 10, status: 'ACTIVE',
        enrollment_mode: 'AUTO', membership_status: 'ACTIVE', teaching_role: roles.includes('LECTURER') ? 'PRIMARY' : null,
      });
    }
    const handler = replies[key];
    if (!handler) throw new Error(`Unexpected request ${key}`);
    return handler(request);
  };
  const session = createLiveIdentitySession({ fetcher });
  const core = createLiveCore(session);
  const ai = createLiveAi(session, core, { pollDelayMs: 0 });
  const authoring = createLivePracticeAuthoring(session, core, ai);
  return {
    calls,
    ai,
    learning: createLiveLearning(session, core, authoring),
    assessment: createLiveAssessment(session, core, ai),
    authoring,
    studio: createLiveExamStudio(session, core),
  };
}

test('GD-06: live-ai decodes step reveal gate fields onto TutorMessage', async () => {
  const h = makeHarness({
    [`GET /api/ai/v1/tutor/conversations/${conversationId}/messages`]: () =>
      Response.json([
        {
          id: messageId,
          role: 'ASSISTANT',
          status: 'COMPLETED',
          mode: 'STEP_BY_STEP',
          content: null,
          created_at: now,
          rendered: {
            step: {
              step: 1,
              total_steps: 2,
              state: 'IN_PROGRESS',
              allow_solution_reveal: true,
              valid_attempts: 1,
              hint_reveal_after: 3,
              attempts_until_reveal: 2,
              can_reveal_solution: false,
            },
            claims: [{ text: 'Hãy thử phân tích bước 1.', basis: 'source', citations: [] }],
          },
        },
      ]),
  });
  const messages = await h.ai.tutor.listMessages!(classId, conversationId);
  assert.equal(messages.length, 1);
  assert.equal(messages[0].allowSolutionReveal, true);
  assert.equal(messages[0].validAttempts, 1);
  assert.equal(messages[0].hintRevealAfter, 3);
  assert.equal(messages[0].attemptsUntilReveal, 2);
  assert.equal(messages[0].canRevealSolution, false);
});

test('Q4 & P0-5: short_essay separates model_answer from rubric and preserves aiMeta on practice proposals', async () => {
  const editorPayload = {
    revision: '1',
    defaultPoints: 2,
    questionTypes: ['single_choice', 'short_essay'],
    editor: {
      practiceId,
      classId,
      className: 'Vật lí 10',
      title: 'Tự luận ngắn',
      topic: 'Động lực học',
      versionLabel: 'V1',
      currentVersionNumber: 1,
      isDraft: true,
      questions: [],
      reviewedCount: 0,
      totalQuestions: 0,
      canPublish: false,
      availableClassSources: [
        { id: documentId, title: 'SGK Vật lí 10', version: 1, isReady: true, documentVersionId, sourceId },
      ],
    },
  };
  const assessmentPayload = {
    class_id: classId,
    assessment_id: assessmentId,
    revision: 1,
    status: 'DRAFT',
    version_number: 1,
    settings: {},
    questions: [],
    rejection_reason: null,
    can_approve: true,
    available_sources: [
      { document_id: documentId, title: 'SGK Vật lí 10', version: 1, accessible: true, document_version_id: documentVersionId, source_id: sourceId, locator: '' },
    ],
  };
  let polls = 0;
  const h = makeHarness(
    {
      [`GET /api/learning/v1/classes/${classId}/practices/${practiceId}/editor`]: () => Response.json(editorPayload),
      [`GET /api/learning/v1/classes/${classId}/assessments/${assessmentId}/draft`]: () => Response.json(assessmentPayload),
      [`POST /api/ai/v1/classes/${classId}/quiz/proposals`]: () =>
        Response.json([{ section: 'Chương 1', level: 'hieu', type: 'short_essay', count: 1 }]),
      [`POST /api/ai/v1/classes/${classId}/quiz/jobs`]: () => Response.json({ id: jobId, status: 'QUEUED' }, { status: 202 }),
      [`GET /api/ai/v1/classes/${classId}/quiz/jobs/${jobId}`]: () =>
        Response.json({ id: jobId, class_id: classId, status: ++polls === 1 ? 'RUNNING' : 'COMPLETED', error_code: null }),
      [`GET /api/ai/v1/classes/${classId}/quiz/jobs/${jobId}/items`]: () =>
        Response.json([
          {
            id: draftId,
            slot_id: 'r0-0',
            status: 'FLAGGED',
            level: 'hieu',
            flags: ['low_confidence'],
            item: {
              type: 'short_essay',
              stem: 'Trình bày định luật II Newton.',
              model_answer: 'Gia tốc cùng hướng với lực tác dụng, F = ma.',
              rubric: '0.5đ nêu biểu thức; 0.5đ giải thích chiều vectơ (chỉ GV).',
              explanation: 'Xem SGK mục Định luật II Newton.',
              evidence: [{ source_id: sourceId, source_spans: [{ start: 0, end: 15, page: 12 }] }],
            },
          },
        ]),
    },
    ['LECTURER'],
  );

  const proposals = await h.authoring.proposeBatch!({
    classId,
    practiceId,
    expectedRevision: '1',
    sourceId: documentId,
    sourceVersion: 1,
    type: 'short_essay',
    count: 1,
  });
  assert.equal(proposals.length, 1);
  assert.equal(proposals[0].question.type, 'short_essay');
  if (proposals[0].question.type === 'short_essay') {
    assert.equal(proposals[0].question.modelAnswer, 'Gia tốc cùng hướng với lực tác dụng, F = ma.');
    assert.equal(proposals[0].question.rubric, '0.5đ nêu biểu thức; 0.5đ giải thích chiều vectơ (chỉ GV).');
  }
  assert.equal(proposals[0].question.aiMeta?.status, 'FLAGGED');
  assert.deepEqual(proposals[0].question.aiMeta?.flags, ['low_confidence']);

  polls = 0;
  const generated = await h.assessment.generateQuestions({
    classId,
    assessmentId,
    documentId,
    version: 1,
    type: 'short_essay',
    instructions: '',
    count: 1,
  });
  assert.equal(generated.length, 1);
  assert.equal(generated[0].modelAnswer, 'Gia tốc cùng hướng với lực tác dụng, F = ma.');
  assert.equal(generated[0].rubric, '0.5đ nêu biểu thức; 0.5đ giải thích chiều vectơ (chỉ GV).');
  assert.equal(generated[0].aiMeta?.status, 'FLAGGED');

  // Wire stripping on student attempts vs editor retention
  const studentSide = practiceQuestion(
    {
      id: 'q-essay',
      type: 'short_essay',
      prompt: 'Giải thích hiện tượng.',
      points: 2,
      modelAnswer: 'Đáp án mẫu bí mật lúc đang làm',
      rubric: 'Thang điểm GV',
      expectedAnswer: 'Ẩn',
    },
    false,
  );
  assert.equal(studentSide.type, 'short_essay');
  if (studentSide.type === 'short_essay') {
    assert.equal(studentSide.modelAnswer, undefined);
    assert.equal(studentSide.rubric, undefined);
    assert.equal(studentSide.expectedAnswer, undefined);
  }
  const editorSide = practiceQuestion(
    {
      id: 'q-essay',
      type: 'short_essay',
      prompt: 'Giải thích hiện tượng.',
      points: 2,
      model_answer: 'Đáp án mẫu',
      rubric: 'Thang điểm GV',
    },
    true,
  );
  if (editorSide.type === 'short_essay') {
    assert.equal(editorSide.modelAnswer, 'Đáp án mẫu');
    assert.equal(editorSide.rubric, 'Thang điểm GV');
  }

  // Assessment wire round-trip
  const decodedEq = editorQuestion({
    id: 'q-a-essay',
    type: 'short_essay',
    prompt: 'Nêu công thức.',
    points: 1,
    key: 'F = ma',
    model_answer: 'F = ma (mẫu HS)',
    rubric: 'Rubric GV',
  });
  assert.equal(decodedEq.modelAnswer, 'F = ma (mẫu HS)');
  const encodedEq = encodeQuestion(decodedEq);
  assert.equal(encodedEq.model_answer, 'F = ma (mẫu HS)');
});

test('P0-1, P0-2, P0-7 & SaveController: self-check nullable isCorrect, partial credit, form_index and short_essay completion', async () => {
  let exportBody: Record<string, unknown> | undefined;
  const h = makeHarness({
    [`POST /api/learning/v1/classes/${classId}/practices/${practiceId}/attempts/${attemptId}/check`]: () =>
      Response.json({
        questionId: 'q-essay',
        isCorrect: null,
        isSelfCheck: true,
        score: null,
        maxScore: 2,
        checkCount: 1,
        modelAnswer: 'Đáp án mẫu tự đối chiếu',
        feedbackTitle: 'Đã ghi nhận bài làm — tự đối chiếu đáp án mẫu',
        explanation: 'So sánh ý chính của em với đáp án mẫu.',
        sourceRef: null,
        sourceReference: null,
      }),
    [`GET /api/learning/v1/classes/${classId}/practices/${practiceId}/attempts/${attemptId}/result`]: () =>
      Response.json({
        classId,
        practiceId,
        attemptId,
        ownerUserId: userId,
        publishedVersionId: versionId,
        publishedVersionNumber: 1,
        className: 'Vật lí 10',
        title: 'Tổng hợp',
        startedAt: now,
        attemptNumber: 1,
        completedAt: now,
        durationMinutes: 5,
        score: { correct: 0, total: 1, percentage: 50, earnedPoints: 0.5, maxPoints: 1 },
        gradableCount: 1,
        selfCheckCount: 1,
        correctCount: 0,
        incorrectCount: 1,
        unansweredCount: 0,
        questions: [
          {
            id: 'q-tf',
            questionNumber: 1,
            prompt: 'Chọn Đúng/Sai',
            type: 'true_false',
            studentAnswerText: 'a: Đúng, b: Đúng',
            correctAnswerText: 'a: Đúng, b: Sai',
            isCorrect: false,
            isSelfCheck: false,
            score: 0.5,
            maxScore: 1,
            explanation: 'Đúng 3/4 ý.',
            sourceReference: null,
            sourceRef: null,
          },
          {
            id: 'q-essay',
            questionNumber: 2,
            prompt: 'Tự luận ngắn',
            type: 'short_essay',
            studentAnswerText: 'Bài làm của em',
            correctAnswerText: 'Đáp án mẫu tự đối chiếu',
            modelAnswer: 'Đáp án mẫu tự đối chiếu',
            isCorrect: null,
            isSelfCheck: true,
            score: null,
            maxScore: 2,
            explanation: 'Tự đối chiếu không tính điểm tự động.',
            sourceReference: null,
            sourceRef: null,
          },
        ],
      }),
    [`POST /api/ai/v1/classes/${classId}/quiz/jobs/${jobId}/export-paper`]: async req => {
      exportBody = (await req.json()) as Record<string, unknown>;
      return Response.json({
        class_id: classId,
        school_id: schoolId,
        idempotency_key: randomUUID(),
        activity_id: assessmentId,
        version_id: versionId,
        target_kind: 'ASSESSMENT',
        question_count: 10,
        learning_item_ids: [randomUUID()],
      });
    },
  });

  const fb = await h.learning.learning.checkPracticeAnswer({
    classId,
    practiceId,
    attemptId,
    questionId: 'q-essay',
    answer: { questionId: 'q-essay', shortAnswerValue: 'Ý kiến của em' },
  });
  assert.equal(fb.isCorrect, null);
  assert.equal(fb.isSelfCheck, true);
  assert.equal(fb.score, null);
  assert.equal(fb.maxScore, 2);
  assert.equal(fb.checkCount, 1);
  assert.equal(fb.modelAnswer, 'Đáp án mẫu tự đối chiếu');

  const res = await h.learning.workspace.load('s.practiceResult', { classId, practiceId, attemptId });
  assert.equal(res.kind, 'ready');
  if (res.kind !== 'ready') return;
  const pr = res.practiceResult!;
  assert.equal(pr.score.percentage, 50);
  assert.equal(pr.score.earnedPoints, 0.5);
  assert.equal(pr.gradableCount, 1);
  assert.equal(pr.selfCheckCount, 1);
  assert.equal(pr.questions[0].score, 0.5);
  assert.equal(pr.questions[1].isCorrect, null);
  assert.equal(pr.questions[1].isSelfCheck, true);
  assert.equal(pr.questions[1].modelAnswer, 'Đáp án mẫu tự đối chiếu');

  await h.studio.exportExamPaper({
    classId,
    jobId,
    targetKind: 'ASSESSMENT',
    title: 'Đề 2',
    formIndex: 2,
  });
  assert.equal(exportBody?.form_index, 2);

  assert.equal(
    isAnswerComplete({ id: 'q-e', type: 'short_essay', prompt: 'P' }, { questionId: 'q-e', shortAnswerValue: 'Lập luận' }),
    true,
  );
  assert.equal(
    isAnswerComplete({ id: 'q-e', type: 'short_essay', prompt: 'P' }, { questionId: 'q-e', shortAnswerValue: '   ' }),
    false,
  );
});
