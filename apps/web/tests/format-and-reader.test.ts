import assert from 'node:assert/strict';
import test from 'node:test';
import { actorInitials, formatDateTimeVi } from '../src/lib/format';
import { cleanReaderParagraph } from '../src/features/document/reader-content';

test('actorInitials extracts clean alphabetic initials from hyphenated and numbered Vietnamese names', () => {
  assert.equal(actorInitials('Học sinh thử 10A - 01'), 'HT');
  assert.equal(actorInitials('Học sinh thử 6A - 15'), 'HT');
  assert.equal(actorInitials('Giáo viên thử nghiệm 01'), 'GN');
  assert.equal(actorInitials('Quản trị viên thử nghiệm'), 'QN');
  assert.equal(actorInitials('Lumi'), 'LU');
  assert.equal(actorInitials('   '), 'L');
});

test('formatDateTimeVi formats UTC ISO timestamps cleanly and preserves non-ISO labels', () => {
  const formatted = formatDateTimeVi('2026-11-22T08:12:29.538886Z');
  assert.match(formatted, /\d{2}\/\d{2}\/2026/);
  assert.equal(formatted.includes('T08:12:29'), false);
  assert.equal(formatDateTimeVi('Mặc định hệ thống'), 'Mặc định hệ thống');
});

test('cleanReaderParagraph strips raw IDP section anchor markers without altering formulas', () => {
  assert.equal(cleanReaderParagraph('1.1.1 Hiện tượng phóng xạ ss1.1.1'), '1.1.1 Hiện tượng phóng xạ');
  assert.equal(cleanReaderParagraph('Các bài toán dẫn đến phương trình vi phân ch1'), 'Các bài toán dẫn đến phương trình vi phân');
});
