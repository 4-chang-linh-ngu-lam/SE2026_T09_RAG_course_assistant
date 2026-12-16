import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { adapter as mockAdapter } from '../dev/mocks/adapter';
import { TutorMessageContent } from '../src/features/tutor/components/tutor-message-content';
import { ApiError } from '../src/lib/api/errors';
import type { TutorConversation, TutorMessage } from '../src/lib/domain';
import {
  applyCompletedTurn,
  buildCitationReaderHref,
  formatConversationPreview,
  groupMessageCitations,
  isPreviewableCitation,
  makeConversationTitle,
  mergeServerConversations,
  replaceConversationMessages,
} from '../src/features/tutor/tutor-state';

const CLASS_101_ID = '00000000-0000-4000-8000-000000000101';

test('makeConversationTitle collapses whitespace and trims cleanly at word boundaries', () => {
  assert.equal(makeConversationTitle('   \n  \t '), 'Hướng dẫn từng bước');
  assert.equal(makeConversationTitle('  Phương   trình   bậc hai  '), 'Phương trình bậc hai');

  const longQuestion =
    'Giải thích cho mình cách xác định cấp và nghiệm tổng quát của phương trình vi phân cấp cao';
  const title = makeConversationTitle(longQuestion);
  assert.ok(title.endsWith('…'));
  assert.ok([...title].length <= 57);
  assert.equal(title, 'Giải thích cho mình cách xác định cấp và nghiệm tổng…');
});

test('mergeServerConversations preserves previously loaded messages on non-active threads', () => {
  const loadedMsg: TutorMessage = {
    id: 'msg-loaded-1',
    conversationId: 'conv-2',
    role: 'user',
    content: 'Câu hỏi cũ đã tải',
    timestamp: '2026-11-23T10:00:00Z',
  };
  const prev: TutorConversation[] = [
    { id: 'conv-1', classId: CLASS_101_ID, title: 'Conv 1', updatedAt: '2026-11-23T10:01:00Z', preview: 'Hi', messages: [] },
    { id: 'conv-2', classId: CLASS_101_ID, title: 'Conv 2', updatedAt: '2026-11-23T10:00:00Z', preview: 'Câu hỏi cũ đã tải', messages: [loadedMsg] },
    { id: 'conv-inflight', classId: CLASS_101_ID, title: 'Đang gửi', updatedAt: '2026-11-23T10:02:00Z', preview: 'Đang hỏi', messages: [] },
  ];
  const incoming: TutorConversation[] = [
    { id: 'conv-1', classId: CLASS_101_ID, title: 'Conv 1', updatedAt: '2026-11-23T10:01:00Z', preview: 'Hi', messages: [] },
    { id: 'conv-2', classId: CLASS_101_ID, title: 'Conv 2', updatedAt: '2026-11-23T10:00:00Z', preview: '', messages: [] },
  ];

  const merged = mergeServerConversations(prev, incoming, new Set(['conv-2']), 'conv-inflight');
  assert.equal(merged.length, 3);
  assert.equal(merged[0].id, 'conv-inflight');
  const conv2 = merged.find(c => c.id === 'conv-2')!;
  assert.equal(conv2.messages.length, 1);
  assert.equal(conv2.messages[0].id, 'msg-loaded-1');
  assert.equal(conv2.preview, 'Câu hỏi cũ đã tải');
});

test('applyCompletedTurn appends user + assistant messages without mutating input or duplicating retries', () => {
  const baseUser: TutorMessage = {
    id: 'u1',
    conversationId: 'conv-1',
    role: 'user',
    content: 'Cho hỏi đạo hàm',
    timestamp: '2026-11-23T10:00:00Z',
  };
  const convs: TutorConversation[] = [
    { id: 'conv-1', classId: CLASS_101_ID, title: 'Đạo hàm', updatedAt: '2026-11-23T10:00:00Z', preview: 'Cũ', messages: [baseUser] },
    { id: 'conv-2', classId: CLASS_101_ID, title: 'Khác', updatedAt: '2026-11-23T09:00:00Z', preview: 'Khác', messages: [] },
  ];

  const pendingUser: TutorMessage = {
    id: 'pending-u2',
    conversationId: 'conv-2',
    role: 'user',
    content: 'Câu mới ở conv 2',
    timestamp: '2026-11-23T10:05:00Z',
  };
  const reply2: TutorMessage = {
    id: 'a2',
    conversationId: 'conv-2',
    role: 'assistant',
    content: 'Trả lời   cho\nconv 2',
    timestamp: '2026-11-23T10:05:05Z',
  };

  const afterAsk = applyCompletedTurn(convs, {
    conversationId: 'conv-2',
    userMessage: pendingUser,
    assistantMessage: reply2,
  });
  assert.equal(afterAsk[0].id, 'conv-2');
  assert.equal(afterAsk[0].messages.length, 2);
  assert.equal(afterAsk[0].preview, 'Trả lời cho conv 2');
  assert.equal(convs[1].messages.length, 0);

  const retryReply: TutorMessage = {
    id: 'a1-retry',
    conversationId: 'conv-1',
    role: 'assistant',
    content: formatConversationPreview('Thử lại thành công'),
    timestamp: '2026-11-23T10:06:00Z',
  };
  const afterRetry = applyCompletedTurn(afterAsk, {
    conversationId: 'conv-1',
    userMessage: null,
    assistantMessage: retryReply,
  });
  assert.equal(afterRetry[0].id, 'conv-1');
  assert.deepEqual(
    afterRetry[0].messages.map(m => m.id),
    ['u1', 'a1-retry'],
  );

  const replaced = replaceConversationMessages(afterRetry, 'conv-1', [
    { ...baseUser, id: 'server-u1' },
    retryReply,
  ]);
  assert.equal(replaced[0].messages[0].id, 'server-u1');
});

test('mockAdapter.tutor.listMessages validates student enrollment and returns conversation messages', async () => {
  await mockAdapter.identity.login({ email: 'minh.tran@lumi.example', password: 'preview' });
  await assert.rejects(
    () => mockAdapter.tutor.listMessages!(CLASS_101_ID, 'conv-tutor-1'),
    (err: unknown) => err instanceof ApiError && err.status === 403,
  );

  await mockAdapter.identity.login({ username: 'minh.anh10a1', password: 'preview' });
  const msgs = await mockAdapter.tutor.listMessages!(CLASS_101_ID, 'conv-tutor-1');
  assert.ok(msgs.length >= 2);
  assert.equal(msgs[0].role, 'user');

  await assert.rejects(
    () => mockAdapter.tutor.listMessages!(CLASS_101_ID, 'missing-conv-id'),
    (err: unknown) => err instanceof ApiError && err.status === 404,
  );
});

test('groupMessageCitations deduplicates repeated page citations and aggregates unique quotes', () => {
  const docHref = `/student/classes/${CLASS_101_ID}/documents/doc-1?page=34`;
  const grouped = groupMessageCitations([
    {
      id: 'c1',
      documentId: 'doc-1',
      documentTitle: 'ban_chinh_sua_final',
      locator: 'Trang 34',
      pageNumber: 34,
      excerpt: 'Phương trình y\' + p(x)y = q(x)',
      readerHref: docHref,
      isAccessible: true,
    },
    {
      id: 'c2',
      documentId: 'doc-1',
      documentTitle: 'ban_chinh_sua_final',
      locator: 'Trang 34',
      pageNumber: 34,
      version: 2,
      excerpt: 'Phương trình y\' + p(x)y = q(x)',
      readerHref: docHref,
      isAccessible: true,
    },
    {
      id: 'c3',
      documentId: 'doc-1',
      documentTitle: 'ban_chinh_sua_final',
      locator: 'Trang 34',
      pageNumber: 34,
      excerpt: 'Với q(x) không đồng nhất bằng 0',
      readerHref: docHref,
      isAccessible: true,
    },
    {
      id: 'c4',
      documentId: 'doc-1',
      documentTitle: 'ban_chinh_sua_final',
      locator: 'Trang 35',
      pageNumber: 35,
      excerpt: 'Định lý tồn tại duy nhất nghiệm',
      readerHref: `/student/classes/${CLASS_101_ID}/documents/doc-1?page=35`,
      isAccessible: true,
    },
    {
      id: 'c5',
      documentId: 'doc-revoked',
      documentTitle: 'Tài liệu đã thu hồi',
      locator: '',
      excerpt: '',
      readerHref: '#',
      isAccessible: false,
    },
  ]);

  assert.equal(grouped.length, 3);
  assert.equal(grouped[0].count, 3);
  assert.equal(grouped[0].primary.version, 2);
  assert.deepEqual(grouped[0].quotes, [
    'Phương trình y\' + p(x)y = q(x)',
    'Với q(x) không đồng nhất bằng 0',
  ]);
  assert.equal(grouped[1].count, 1);
  assert.equal(grouped[2].primary.isAccessible, false);

  assert.equal(isPreviewableCitation(grouped[0].primary), true);
  assert.equal(isPreviewableCitation(grouped[2].primary), false);
  assert.equal(
    isPreviewableCitation({
      ...grouped[0].primary,
      readerHref: `/student/classes/${CLASS_101_ID}/documents`,
    }),
    false,
  );
  assert.equal(
    buildCitationReaderHref(`/student/classes/${CLASS_101_ID}/documents/doc-1`, {
      pageNumber: 34,
      version: 2,
      quote: 'Trích đoạn',
    }),
    `/student/classes/${CLASS_101_ID}/documents/doc-1?page=34&version=2&quote=Tr%C3%ADch+%C4%91o%E1%BA%A1n`,
  );
});

test('TutorMessageContent renders bold text and nested inline math without infinite regex recursion', () => {
  const html = renderToStaticMarkup(
    React.createElement(TutorMessageContent, {
      content: 'Thời gian làm bài là **45 phút** và công thức **giá trị $x^2 + 1$** cho **câu 1**.\n\n- **Ý 1:** `code` và $a + b$.\n- **Ý 2:** Hoàn tất.',
    }),
  );
  assert.match(html, /<strong>45 phút<\/strong>/);
  assert.match(html, /<strong>giá trị <math/);
  assert.match(html, /<strong>câu 1<\/strong>/);
  assert.match(html, /<strong>Ý 1:<\/strong>/);
  assert.match(html, /<strong>Ý 2:<\/strong>/);
});

test('TutorMessageContent renders standalone numeric inline math like $1$ and $0,25$', () => {
  const html = renderToStaticMarkup(
    React.createElement(TutorMessageContent, {
      content: 'Số nguyên nằm từ $-3$ đến trước $1$ (mỗi câu $0,25$ điểm).',
    }),
  );
  assert.doesNotMatch(html, /\$1\$/);
  assert.doesNotMatch(html, /\$0,25\$/);
  assert.match(html, /<math/);
});
