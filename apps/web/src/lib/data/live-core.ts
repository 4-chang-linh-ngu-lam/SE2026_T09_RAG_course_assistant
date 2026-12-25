import { routeHref } from '@/config/routes';
import { ApiError } from '../api/errors';
import type { HttpRequest } from '../api/http';
import type { CalendarEvent, ClassSummary, FeedComment, FeedPost, NotificationItem, Page, User, WorkspaceData } from '../domain';
import type { DataAdapter } from './port';
import type { LiveIdentitySession } from './live-identity';

type Request = HttpRequest;
type RecordValue = Record<string, unknown>;

function invalid(): never {
  throw new ApiError('CONTRACT_MISMATCH', 'Dữ liệu máy chủ chưa đúng hợp đồng hiện tại. Vui lòng thử lại sau.', 502);
}

function record(value: unknown): RecordValue {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as RecordValue : invalid();
}

function string(value: unknown): string {
  return typeof value === 'string' ? value : invalid();
}

function optionalString(value: unknown): string | undefined {
  return value === undefined || value === null ? undefined : string(value);
}

function validDate(value: unknown): Date {
  const parsed = new Date(string(value));
  if (!Number.isFinite(parsed.getTime())) return invalid();
  return parsed;
}

function uuidOrUndefined(value: unknown): string | undefined {
  const id = optionalString(value);
  if (id === undefined) return undefined;
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)) return invalid();
  return id;
}

function page<T>(value: unknown, decode: (row: unknown) => T): Page<T> {
  const source = record(value);
  if (!Array.isArray(source.items)) return invalid();
  return { items: source.items.map(decode), next_cursor: optionalString(source.next_cursor) ?? null };
}

function decodeClass(value: unknown): ClassSummary {
  const source = record(value);
  const grade = source.grade_level;
  if (typeof grade !== 'number' || !Number.isInteger(grade) || grade < 6 || grade > 12) return invalid();
  if (!['ACTIVE', 'ARCHIVED'].includes(String(source.status))) return invalid();
  if (!['AUTO', 'MANUAL'].includes(String(source.enrollment_mode))) return invalid();
  const teachingRole = source.teaching_role;
  const membershipStatus = source.membership_status;
  if (membershipStatus != null && !['ACTIVE', 'ENDED'].includes(String(membershipStatus))) return invalid();
  if (teachingRole !== undefined && teachingRole !== null && !['PRIMARY', 'ASSISTING'].includes(String(teachingRole))) return invalid();
  return {
    id: string(source.id),
    code: optionalString(source.code) ?? '',
    name: string(source.name),
    status: source.status as ClassSummary['status'],
    metadata: `Khối ${grade} · ${source.enrollment_mode === 'AUTO' ? 'Tự động' : 'Quản lý'}`,
    teacherName: optionalString(source.primary_teacher_name),
    ...(membershipStatus ? { membershipStatus: membershipStatus as ClassSummary['membershipStatus'] } : {}),
    studentCount: source.student_count == null ? undefined : typeof source.student_count === 'number' && Number.isInteger(source.student_count) && source.student_count >= 0 ? source.student_count : invalid(),
    ...(teachingRole ? { teachingRole: teachingRole as ClassSummary['teachingRole'] } : {}),
  };
}

function isCurrentlyAssignedTeacher(klass: ClassSummary): boolean {
  return klass.teachingRole === 'PRIMARY' || klass.teachingRole === 'ASSISTING';
}

function decodeComment(value: unknown, postId: string, actor: User, canModerate = false): FeedComment {
  const source = record(value), author = record(source.author);
  const authorId = string(author.id);
  return {
    id: string(source.id),
    postId: string(source.post_id) || postId,
    authorId,
    authorName: optionalString(author.display_name) ?? 'Người dùng',
    content: string(source.body),
    createdAt: string(source.created_at),
    canDelete: authorId === actor.id || canModerate,
  };
}

function decodePost(
  value: unknown,
  actor: User,
  comments: FeedComment[] = [],
  commentsNextCursor: string | null = null,
  canModerate = false,
  commentsLoaded = true,
): FeedPost {
  const source = record(value), author = record(source.author);
  const authorId = string(author.id), classId = string(source.class_id);
  const rawCount = source.comment_count;
  const commentCount = typeof rawCount === 'number' && Number.isInteger(rawCount) && rawCount >= 0 ? rawCount : undefined;
  return {
    id: string(source.id),
    classId,
    authorId,
    authorName: optionalString(author.display_name) ?? 'Người dùng',
    content: string(source.body),
    createdAt: string(source.created_at),
    updatedAt: string(source.updated_at),
    canEdit: authorId === actor.id,
    canDelete: authorId === actor.id || canModerate,
    comments,
    commentsNextCursor,
    ...(commentCount !== undefined ? { commentCount } : {}),
    commentsLoaded,
  };
}

function localDate(value: Date): string {
  return `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, '0')}-${String(value.getDate()).padStart(2, '0')}`;
}

function decodeCalendarEvent(value: unknown, className?: string): CalendarEvent {
  const source = record(value);
  const startsAt = validDate(source.starts_at), endsAt = validDate(source.ends_at);
  if (startsAt >= endsAt) return invalid();
  const origin = string(source.origin);
  if (!['CORE', 'LEARNING'].includes(origin)) return invalid();
  return {
    id: string(source.id),
    classId: string(source.class_id),
    className,
    title: string(source.title),
    description: optionalString(source.description),
    category: 'CLASS',
    start: startsAt.toISOString(),
    end: endsAt.toISOString(),
    date: localDate(startsAt),
    timeRange: `${startsAt.toLocaleTimeString('vi-VN', { hour: '2-digit', minute: '2-digit' })} – ${endsAt.toLocaleTimeString('vi-VN', { hour: '2-digit', minute: '2-digit' })}`,
    readOnly: origin === 'LEARNING',
  };
}

type NotificationDescriptor = {
  title: string;
  content: string;
  category: NotificationItem['category'];
  categoryLabel: string;
  targetHref?: string;
  targetLabel?: string;
  secondaryHref?: string;
  secondaryLabel?: string;
  actionHint?: string;
};

function describeNotification(
  type: string,
  payload: RecordValue,
  actor: User,
  classesById: Map<string, ClassSummary>,
): NotificationDescriptor {
  const classId = uuidOrUndefined(payload.class_id);
  const resourceId = uuidOrUndefined(payload.resource_id);
  const destinationClassId = uuidOrUndefined(payload.destination_class_id);
  const cls = classId ? classesById.get(classId) : undefined;
  const destCls = destinationClassId ? classesById.get(destinationClassId) : undefined;
  const isLecturer = actor.roles.includes('LECTURER');
  const isStudent = actor.roles.includes('STUDENT');
  const isAdmin = actor.roles.includes('ADMIN');
  const classEndedOrArchived = Boolean(cls && (cls.status === 'ARCHIVED' || cls.membershipStatus === 'ENDED'));

  if (type === 'CLASS_ENROLLMENT_CHANGED' || type === 'CLASS_ENROLLMENT_MODE_CHANGED') {
    const isMode = type === 'CLASS_ENROLLMENT_MODE_CHANGED';
    return {
      title: isMode ? 'Chế độ ghi danh đã thay đổi' : 'Danh sách lớp đã thay đổi',
      content: isMode
        ? 'Cơ chế ghi danh tự động hoặc quản lý thủ công của lớp đã được cập nhật.'
        : 'Thông tin ghi danh thành viên của lớp đã được cập nhật.',
      category: 'CLASS',
      categoryLabel: 'Ghi danh',
      targetHref: isLecturer ? routeHref('t.classes') ?? undefined : isStudent ? routeHref('s.classes') ?? undefined : isAdmin && classId ? routeHref('a.enrollment', { classId }) ?? undefined : undefined,
      targetLabel: isAdmin ? 'Quản lý ghi danh' : 'Mở danh sách lớp',
      ...(!isAdmin && classId && !classEndedOrArchived
        ? {
            secondaryHref: routeHref(isLecturer ? 't.overview' : 's.overview', { classId }) ?? undefined,
            secondaryLabel: 'Vào tổng quan lớp',
          }
        : {}),
      actionHint: 'Kiểm tra danh sách lớp hiện tại để xác nhận quyền truy cập và lịch học của bạn.',
    };
  }
  if (type === 'CLASS_TEACHERS_CHANGED') {
    return {
      title: 'Phân công giáo viên đã thay đổi',
      content: 'Phân công giáo viên chính hoặc giáo viên phối hợp của lớp đã được cập nhật.',
      category: 'CLASS',
      categoryLabel: 'Phân công',
      targetHref: isLecturer ? routeHref('t.classes') ?? undefined : isStudent ? routeHref('s.classes') ?? undefined : isAdmin && classId ? routeHref('a.classSettings', { classId }) ?? undefined : undefined,
      targetLabel: isAdmin ? 'Cấu hình lớp học' : 'Mở danh sách lớp',
    };
  }
  if (type === 'CLASS_STATUS_CHANGED') {
    const status = optionalString(payload.status);
    if (status === 'ARCHIVED') {
      return {
        title: 'Lớp học đã được lưu trữ',
        content: 'Lớp học đã chuyển sang trạng thái lưu trữ. Học sinh chỉ có thể xem lại lịch sử học tập cá nhân.',
        category: 'CLASS',
        categoryLabel: 'Lưu trữ lớp',
        targetHref: isStudent && classId ? routeHref('s.history', { classId }) ?? undefined : isLecturer ? routeHref('t.classes') ?? undefined : isStudent ? routeHref('s.classes') ?? undefined : isAdmin && classId ? routeHref('a.lifecycle', { classId }) ?? undefined : undefined,
        targetLabel: isStudent && classId ? 'Xem lịch sử lớp' : isAdmin ? 'Quản lý vòng đời lớp' : 'Mở danh sách lớp',
      };
    }
    if (status === 'ACTIVE') {
      return {
        title: 'Lớp học đã được khôi phục',
        content: 'Lớp học đã hoạt động trở lại và mở lại quyền truy cập nội dung lớp.',
        category: 'CLASS',
        categoryLabel: 'Khôi phục lớp',
        targetHref: classId ? (isLecturer ? routeHref('t.overview', { classId }) ?? undefined : isStudent ? routeHref('s.overview', { classId }) ?? undefined : isAdmin ? routeHref('a.classSettings', { classId }) ?? undefined : undefined) : undefined,
        targetLabel: isAdmin ? 'Cấu hình lớp học' : 'Vào lớp học',
      };
    }
    return {
      title: 'Trạng thái lớp đã thay đổi',
      content: 'Trạng thái lớp học đã được cập nhật.',
      category: 'CLASS',
      categoryLabel: 'Lớp học',
      targetHref: isLecturer ? routeHref('t.classes') ?? undefined : isStudent ? routeHref('s.classes') ?? undefined : isAdmin ? routeHref('a.classes') ?? undefined : undefined,
      targetLabel: 'Mở danh sách lớp',
    };
  }
  if (type === 'CLASS_STUDENT_TRANSFERRED') {
    return {
      title: 'Thông tin chuyển lớp',
      content: destCls
        ? `Ghi danh của bạn đã được chuyển sang lớp ${destCls.name}.`
        : 'Ghi danh lớp học của bạn đã được cập nhật sang lớp mới.',
      category: 'CLASS',
      categoryLabel: 'Chuyển lớp',
      targetHref: isStudent && destinationClassId
        ? routeHref('s.overview', { classId: destinationClassId }) ?? routeHref('s.classes') ?? undefined
        : isStudent
          ? routeHref('s.classes') ?? undefined
          : isAdmin && classId
            ? routeHref('a.enrollment', { classId }) ?? undefined
            : undefined,
      targetLabel: isStudent && destinationClassId ? 'Vào lớp mới' : 'Mở danh sách lớp',
      ...(isStudent && classId
        ? { secondaryHref: routeHref('s.history', { classId }) ?? undefined, secondaryLabel: 'Xem lịch sử lớp cũ' }
        : {}),
    };
  }
  if (type === 'HOMEROOM_STUDENT_TRANSFERRED') {
    return {
      title: 'Thông tin lớp hành chính',
      content: 'Danh sách lớp hành chính của bạn đã được cập nhật.',
      category: 'CLASS',
      categoryLabel: 'Lớp hành chính',
      targetHref: isStudent ? routeHref('s.classes') ?? undefined : isAdmin ? routeHref('a.homerooms') ?? undefined : undefined,
      targetLabel: isAdmin ? 'Quản lý lớp hành chính' : 'Mở danh sách lớp',
    };
  }
  if (type === 'SOCIAL_POST_CREATED') {
    return {
      title: 'Bài viết mới',
      content: 'Có bài viết mới trong bảng tin lớp.',
      category: 'CLASS',
      categoryLabel: 'Bảng tin',
      targetHref: classId ? (isLecturer ? routeHref('t.feed', { classId }) ?? undefined : isStudent ? routeHref('s.feed', { classId }) ?? undefined : undefined) : undefined,
      targetLabel: 'Mở bảng tin',
    };
  }
  if (type === 'SOCIAL_COMMENT_CREATED') {
    return {
      title: 'Bình luận mới',
      content: 'Có bình luận mới phản hồi trên bài viết của bạn trong bảng tin lớp.',
      category: 'CLASS',
      categoryLabel: 'Thảo luận',
      targetHref: classId ? (isLecturer ? routeHref('t.feed', { classId }) ?? undefined : isStudent ? routeHref('s.feed', { classId }) ?? undefined : undefined) : undefined,
      targetLabel: 'Mở bảng tin',
    };
  }
  if (type === 'CALENDAR_DEADLINE_CHANGED') {
    return {
      title: 'Lịch lớp học đã cập nhật',
      content: 'Thời hạn hoặc sự kiện học tập của lớp đã thay đổi.',
      category: 'ASSIGNMENT',
      categoryLabel: 'Hạn nộp',
      targetHref: classId ? (isLecturer ? routeHref('t.calendar', { classId }) ?? undefined : isStudent ? routeHref('s.calendar', { classId }) ?? undefined : undefined) : undefined,
      targetLabel: 'Mở lịch',
      ...(classId && !classEndedOrArchived
        ? {
            secondaryHref: isLecturer ? routeHref('t.activities', { classId }) ?? undefined : isStudent ? routeHref('s.assignments', { classId }) ?? undefined : undefined,
            secondaryLabel: isLecturer ? 'Mở hoạt động lớp' : isStudent ? 'Xem bài tập lớp' : undefined,
          }
        : {}),
    };
  }
  if (type === 'CALENDAR_EVENT_CHANGED') {
    const action = optionalString(payload.action);
    const title = action === 'CREATED' ? 'Lịch lớp có sự kiện mới' : action === 'DELETED' ? 'Sự kiện lịch lớp đã được hủy' : 'Sự kiện lịch lớp đã cập nhật';
    const content = action === 'CREATED'
      ? 'Giáo viên vừa thêm sự kiện mới vào lịch học của lớp.'
      : action === 'DELETED'
        ? 'Một sự kiện trên lịch học của lớp vừa được xóa bỏ.'
        : 'Thông tin hoặc khung giờ của sự kiện trên lịch lớp vừa được điều chỉnh.';
    return {
      title,
      content,
      category: 'CLASS',
      categoryLabel: 'Lịch học',
      targetHref: classId ? (isLecturer ? routeHref('t.calendar', { classId }) ?? undefined : isStudent ? routeHref('s.calendar', { classId }) ?? undefined : undefined) : undefined,
      targetLabel: 'Mở lịch lớp',
    };
  }
  if (type === 'ASSESSMENT_RESULT_RELEASED') {
    const historyHref = resourceId ? routeHref('s.historyResult', { resultId: resourceId }) ?? undefined : undefined;
    return {
      title: 'Đã công bố kết quả kiểm tra',
      content: 'Bạn có thể xem kết quả trong danh sách bài kiểm tra.',
      category: 'EXAM',
      categoryLabel: 'Kết quả kiểm tra',
      targetHref: classId && isStudent
        ? (classEndedOrArchived && historyHref ? historyHref : routeHref('s.assessments', { classId }) ?? undefined)
        : undefined,
      targetLabel: classEndedOrArchived ? 'Xem kết quả lưu trữ' : 'Mở danh sách bài kiểm tra',
      ...(!classEndedOrArchived && isStudent && historyHref
        ? { secondaryHref: historyHref, secondaryLabel: 'Xem bảng điểm chi tiết' }
        : {}),
      actionHint: 'Bạn có thể rà soát đáp án chi tiết và gửi yêu cầu phúc khảo trong thời hạn quy định.',
    };
  }
  if (type === 'ASSIGNMENT_GRADED') {
    const historyHref = resourceId ? routeHref('s.historyResult', { resultId: resourceId }) ?? undefined : undefined;
    return {
      title: 'Bài tập đã được chấm điểm',
      content: 'Giáo viên đã chấm bài nộp và công bố điểm cùng nhận xét cho bạn.',
      category: 'ASSIGNMENT',
      categoryLabel: 'Chấm bài tập',
      targetHref: classId && isStudent
        ? (classEndedOrArchived && historyHref ? historyHref : routeHref('s.assignments', { classId }) ?? undefined)
        : undefined,
      targetLabel: classEndedOrArchived ? 'Xem kết quả lưu trữ' : 'Mở bài tập & điểm',
      ...(!classEndedOrArchived && isStudent && historyHref
        ? { secondaryHref: historyHref, secondaryLabel: 'Xem chi tiết điểm' }
        : {}),
    };
  }
  if (type === 'GRADE_PROPOSAL_PENDING') {
    return {
      title: 'Đề xuất điều chỉnh điểm đang chờ duyệt',
      content: 'Mở hàng chờ chấm để xem đề xuất.',
      category: 'EXAM',
      categoryLabel: 'Duyệt sửa điểm',
      targetHref: classId && isLecturer ? routeHref('t.gradingQueue', { classId }) ?? undefined : undefined,
      targetLabel: 'Mở hàng chờ chấm',
      ...(classId && resourceId && isLecturer
        ? { secondaryHref: routeHref('t.correctionApproval', { classId, proposalId: resourceId }) ?? undefined, secondaryLabel: 'Xem hồ sơ đề xuất' }
        : {}),
    };
  }
  if (type === 'GRADE_REVISION_APPROVED') {
    return {
      title: 'Điểm số của bạn đã được cập nhật',
      content: 'Đề xuất điều chỉnh điểm đã được giáo viên chính phê duyệt chính thức.',
      category: 'EXAM',
      categoryLabel: 'Cập nhật điểm',
      targetHref: classId && isStudent
        ? (classEndedOrArchived ? routeHref('s.history', { classId }) ?? undefined : routeHref('s.progress', { classId }) ?? undefined)
        : undefined,
      targetLabel: classEndedOrArchived ? 'Xem lịch sử lớp' : 'Xem tiến độ & điểm',
    };
  }
  if (type === 'APPEAL_CREATED') {
    return {
      title: 'Có yêu cầu phúc khảo mới từ học sinh',
      content: 'Học sinh vừa gửi yêu cầu xem xét lại điểm bài làm. Vui lòng kiểm tra và phản hồi.',
      category: 'EXAM',
      categoryLabel: 'Phúc khảo mới',
      targetHref: classId && isLecturer
        ? (resourceId ? routeHref('t.correction', { classId, appealId: resourceId }) ?? undefined : routeHref('t.gradingQueue', { classId }) ?? undefined)
        : undefined,
      targetLabel: resourceId ? 'Xem yêu cầu phúc khảo' : 'Mở hàng chờ chấm',
      ...(classId && resourceId && isLecturer
        ? { secondaryHref: routeHref('t.gradingQueue', { classId }) ?? undefined, secondaryLabel: 'Mở hàng chờ chấm' }
        : {}),
    };
  }
  if (type === 'APPEAL_RESOLVED') {
    return {
      title: 'Yêu cầu phúc khảo đã được giải quyết',
      content: 'Bạn có thể xem kết quả phúc khảo trong danh sách bài kiểm tra.',
      category: 'EXAM',
      categoryLabel: 'Phúc khảo',
      targetHref: classId && isStudent
        ? (classEndedOrArchived ? routeHref('s.history', { classId }) ?? undefined : routeHref('s.assessments', { classId }) ?? undefined)
        : undefined,
      targetLabel: classEndedOrArchived ? 'Xem lịch sử lớp' : 'Mở danh sách bài kiểm tra',
    };
  }
  if (type === 'ASSESSMENT_APPROVAL_PENDING') {
    return {
      title: 'Có đề kiểm tra đang chờ duyệt công bố',
      content: 'Giáo viên phối hợp vừa trình đề kiểm tra chờ giáo viên chính kiểm tra và phê duyệt.',
      category: 'EXAM',
      categoryLabel: 'Duyệt đề thi',
      targetHref: classId && isLecturer
        ? (resourceId ? routeHref('t.assessmentApproval', { classId, assessmentId: resourceId }) ?? undefined : routeHref('t.activities', { classId }) ?? undefined)
        : undefined,
      targetLabel: resourceId ? 'Mở trang duyệt đề' : 'Mở hoạt động lớp',
    };
  }
  if (type === 'ASSESSMENT_APPROVAL_REJECTED') {
    return {
      title: 'Đề kiểm tra cần chỉnh sửa lại',
      content: 'Đề kiểm tra vừa được trả lại kèm góp ý để chỉnh sửa trước khi duyệt công bố.',
      category: 'EXAM',
      categoryLabel: 'Trả lại đề',
      targetHref: classId && isLecturer
        ? (resourceId ? routeHref('t.assessmentEditor', { classId, assessmentId: resourceId }) ?? undefined : routeHref('t.activities', { classId }) ?? undefined)
        : undefined,
      targetLabel: resourceId ? 'Mở trình soạn đề' : 'Mở hoạt động lớp',
    };
  }
  if (type === 'PRACTICE_PUBLISHED') {
    return {
      title: 'Có bài luyện tập mới trong lớp',
      content: 'Giáo viên đã công bố một bài luyện tập mới để học sinh ôn tập kiến thức.',
      category: 'ASSIGNMENT',
      categoryLabel: 'Luyện tập',
      targetHref: classId
        ? (isLecturer ? routeHref('t.activities', { classId }) ?? undefined : isStudent && !classEndedOrArchived ? routeHref('s.practice', { classId }) ?? undefined : undefined)
        : undefined,
      targetLabel: isLecturer ? 'Mở hoạt động lớp' : 'Vào danh sách luyện tập',
    };
  }
  if (type === 'ASSIGNMENT_DEADLINE_EXTENDED') {
    return {
      title: 'Hạn nộp bài tập của bạn đã được gia hạn',
      content: 'Giáo viên vừa điều chỉnh gia hạn thời gian nộp bài tập riêng cho bạn.',
      category: 'ASSIGNMENT',
      categoryLabel: 'Gia hạn nộp bài',
      targetHref: classId && isStudent && !classEndedOrArchived
        ? (resourceId ? routeHref('s.assignment', { classId, assignmentId: resourceId }) ?? undefined : routeHref('s.assignments', { classId }) ?? undefined)
        : undefined,
      targetLabel: 'Mở bài tập',
    };
  }
  return {
    title: 'Thông báo mới',
    content: 'Bạn có một thông báo mới từ hệ thống Lumi.',
    category: 'SYSTEM',
    categoryLabel: 'Hệ thống',
  };
}

function decodeNotification(value: unknown, actor: User, classesById: Map<string, ClassSummary>): NotificationItem {
  const source = record(value), type = string(source.type), payload = record(source.payload_json);
  if (typeof source.read !== 'boolean') return invalid();
  const classId = uuidOrUndefined(payload.class_id);
  const className = classId ? classesById.get(classId)?.name : undefined;
  const spec = describeNotification(type, payload, actor, classesById);
  return {
    id: string(source.id),
    userId: actor.id,
    eventType: type,
    title: spec.title,
    content: className ? `${spec.content} (${className})` : spec.content,
    category: spec.category,
    categoryLabel: spec.categoryLabel,
    createdAt: string(source.created_at),
    isRead: source.read,
    ...(classId ? { classId } : {}),
    ...(className ? { className } : {}),
    ...(spec.targetHref && spec.targetLabel ? { targetHref: spec.targetHref, targetLabel: spec.targetLabel } : {}),
    ...(spec.secondaryHref && spec.secondaryLabel ? { secondaryHref: spec.secondaryHref, secondaryLabel: spec.secondaryLabel } : {}),
    ...(spec.actionHint ? { actionHint: spec.actionHint } : {}),
  };
}

async function allPages<T>(request: Request, id: 'classes' | 'calendarEvents', decode: (item: unknown) => T, pathParams?: Record<string, string>, query: Record<string, string | number | undefined> = {}, signal?: AbortSignal): Promise<T[]> {
  const result: T[] = [];
  let cursor: string | undefined;
  for (let pageNumber = 0; pageNumber < 20; pageNumber++) {
    const response = await request(id, { pathParams, query: { ...query, limit: 100, cursor }, signal });
    const next = page(response, decode);
    result.push(...next.items);
    if (!next.next_cursor) return result;
    cursor = next.next_cursor;
  }
  throw new ApiError('PAGE_LIMIT', 'Dữ liệu có quá nhiều trang để tải an toàn. Hãy thu hẹp phạm vi.', 413);
}

async function allNotificationPages(request: Request, signal?: AbortSignal): Promise<{ items: unknown[]; unreadCount: number; nextCursor: string | null }> {
  const items: unknown[] = [];
  let cursor: string | undefined, unreadCount = 0;
  for (let pageNumber = 0; pageNumber < 20; pageNumber++) {
    const source = record(await request('notifications', { query: { limit: 100, cursor }, signal }));
    if (!Array.isArray(source.items) || typeof source.unread_count !== 'number'
      || !Number.isInteger(source.unread_count) || source.unread_count < 0) return invalid();
    items.push(...source.items);
    unreadCount = source.unread_count;
    const next = optionalString(source.next_cursor);
    if (!next) return { items, unreadCount, nextCursor: null };
    cursor = next;
  }
  return { items, unreadCount, nextCursor: cursor ?? null };
}

function toIso(value: string | undefined): string {
  if (!value) throw new ApiError('VALIDATION_ERROR', 'Cần có thời gian bắt đầu và kết thúc.', 422);
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) throw new ApiError('VALIDATION_ERROR', 'Thời gian sự kiện không hợp lệ.', 422);
  return date.toISOString();
}

export function createLiveCore(session: LiveIdentitySession) {
  const CLASS_TTL_MS = 60_000;
  const EVENTS_TTL_MS = 30_000;
  const POSTS_TTL_MS = 20_000;
  const NOTIF_TTL_MS = 15_000;

  const classCache = new Map<string, { expiresAt: number; map: Map<string, ClassSummary> }>();
  const readCache = new Map<string, { expiresAt: number; value: unknown }>();
  const inflight = new Map<string, Promise<unknown>>();

  function invalidatePrefix(prefix: string) {
    for (const key of readCache.keys()) {
      if (key.startsWith(prefix)) readCache.delete(key);
    }
    for (const key of inflight.keys()) {
      if (key.startsWith(prefix)) inflight.delete(key);
    }
  }

  async function cachedRead<T>(key: string, ttlMs: number, loader: () => Promise<T>, force = false): Promise<T> {
    if (!force) {
      const hit = readCache.get(key);
      if (hit && hit.expiresAt > Date.now()) return hit.value as T;
    }
    const pending = inflight.get(key);
    if (pending) return pending as Promise<T>;
    const promise = loader()
      .then(value => {
        readCache.set(key, { expiresAt: Date.now() + ttlMs, value });
        return value;
      })
      .finally(() => {
        if (inflight.get(key) === promise) inflight.delete(key);
      });
    inflight.set(key, promise);
    return promise;
  }

  async function actor(): Promise<User> {
    const current = session.currentUser() ?? await session.identity.restore();
    if (!current) throw new ApiError('UNAUTHENTICATED', 'Phiên đăng nhập đã hết hạn.', 401);
    return current;
  }

  async function readClasses(_signal?: AbortSignal): Promise<ClassSummary[]> {
    const current = await actor();
    const map = await readCachedClassMap(current.id);
    return Array.from(map.values());
  }

  async function readCachedClassMap(actorId: string, _signal?: AbortSignal, force = false): Promise<Map<string, ClassSummary>> {
    const cached = classCache.get(actorId);
    if (!force && cached && cached.expiresAt > Date.now()) return cached.map;
    const key = `classes:${actorId}`;
    try {
      const classes = await cachedRead(
        key,
        CLASS_TTL_MS,
        () => session.authenticated(request => allPages(request, 'classes', decodeClass, undefined, {})),
        force,
      );
      const map = new Map(classes.map(cls => [cls.id, cls]));
      classCache.set(actorId, { expiresAt: Date.now() + CLASS_TTL_MS, map });
      return map;
    } catch {
      return cached?.map ?? new Map<string, ClassSummary>();
    }
  }

  async function readClass(classId: string, _signal?: AbortSignal) {
    const current = await actor();
    const listCached = classCache.get(current.id);
    if (listCached && listCached.expiresAt > Date.now()) {
      const hit = listCached.map.get(classId);
      if (hit) return hit;
    }
    return cachedRead(
      `classDetail:${current.id}:${classId}`,
      CLASS_TTL_MS,
      () => session.authenticated(async request => decodeClass(await request('classDetail', { pathParams: { classId } }))),
    );
  }

  async function readClassMembers(classId: string, _signal?: AbortSignal) {
    const current = await actor();
    return cachedRead(
      `members:${current.id}:${classId}`,
      CLASS_TTL_MS,
      () => session.authenticated(async request => {
        const values = await request('classMembers', { pathParams: { classId } });
        if (!Array.isArray(values)) return invalid();
        return values.map(value => {
          const source = record(value);
          return { id: string(source.student_id), displayName: optionalString(source.student_display_name) };
        }).sort((a, b) => (a.displayName ?? '').localeCompare(b.displayName ?? '', 'vi') || a.id.localeCompare(b.id));
      }),
    );
  }

  async function readPosts(classId: string, cursor?: string, signal?: AbortSignal): Promise<Page<FeedPost>> {
    const current = await actor();
    const loader = () => session.authenticated(async request => {
      const [classData, rawPosts] = await Promise.all([
        readClass(classId),
        request('posts', { pathParams: { classId }, query: { limit: 20, cursor }, signal: cursor ? signal : undefined }),
      ]);
      const canModerate = classData.teachingRole === 'PRIMARY' || classData.teachingRole === 'ASSISTING';
      const posts = page(rawPosts, item => decodePost(item, current, [], null, canModerate, false));
      return { items: posts.items, next_cursor: posts.next_cursor };
    });
    if (cursor) return loader();
    return cachedRead(`posts:${classId}:${current.id}`, POSTS_TTL_MS, loader);
  }

  async function readComments(classId: string, postId: string, cursor?: string, signal?: AbortSignal): Promise<Page<FeedComment>> {
    return session.authenticated(async request => {
      const current = await actor();
      const [classData, rawComments] = await Promise.all([
        readClass(classId, signal),
        request('comments', { pathParams: { classId, postId }, query: { limit: 20, cursor }, signal }),
      ]);
      const canModerate = classData.teachingRole === 'PRIMARY' || classData.teachingRole === 'ASSISTING';
      return page(rawComments, item => decodeComment(item, postId, current, canModerate));
    });
  }

  async function readEvents(classId: string, className?: string, _signal?: AbortSignal, range?: { from: string; to: string }): Promise<CalendarEvent[]> {
    const current = await actor();
    const key = `events:${classId}:${current.id}:${range?.from ?? ''}:${range?.to ?? ''}`;
    return cachedRead(
      key,
      EVENTS_TTL_MS,
      () => session.authenticated(request => allPages(request, 'calendarEvents', item => decodeCalendarEvent(item, className), { classId }, range)),
    );
  }

  async function readRecentClassPosts(classes: ClassSummary[], current: User, signal?: AbortSignal) {
    const active = classes.filter(item => item.status === 'ACTIVE');
    return session.authenticated(async request => Promise.all(active.map(async cls => {
      const snapshot = page(await request('posts', { pathParams: { classId: cls.id }, query: { limit: 1 }, signal }), item => item);
      const first = snapshot.items[0];
      if (!first) return null;
      const post = decodePost(first, current);
      return {
        id: post.id,
        studentName: post.authorName,
        className: cls.name,
        classId: cls.id,
        createdAt: post.createdAt,
        content: post.content,
      };
    }))).then(items => items.filter((item): item is NonNullable<typeof item> => item !== null).sort((a, b) => b.createdAt.localeCompare(a.createdAt)));
  }

  function localDayRange() {
    const start = new Date();
    start.setHours(0, 0, 0, 0);
    const end = new Date(start);
    end.setDate(end.getDate() + 1);
    return { from: start.toISOString(), to: end.toISOString() };
  }

  async function loadWorkspace(routeId: string, params: Record<string, string>, signal?: AbortSignal): Promise<WorkspaceData> {
    const current = await actor();
    const pendingCapabilities = ['Learner Intelligence'];
    if (['s.home', 's.classes'].includes(routeId)) {
      const classes = await readClasses(signal);
      if (routeId === 's.home') return { kind: 'ready', classes, pendingCapabilities, studentHome: { activeClasses: classes.filter(row => row.status === 'ACTIVE'), upcomingTasks: [], recentStudies: [], tutorSuggestions: [] } };
      return { kind: 'ready', classes, pendingCapabilities };
    }
    if (['t.home', 't.classes'].includes(routeId)) {
      const classes = (await readClasses(signal)).filter(isCurrentlyAssignedTeacher);
      if (routeId === 't.home') {
        const range = localDayRange();
        const [todaySchedule, recentDiscussions, rosters] = await Promise.all([
          Promise.all(classes.filter(cls => cls.status === 'ACTIVE').map(cls => readEvents(cls.id, cls.name, signal, range))).then(rows => rows.flat()),
          readRecentClassPosts(classes, current, signal),
          Promise.all(classes.filter(cls => cls.status === 'ACTIVE').map(cls => readClassMembers(cls.id, signal))),
        ]);
        return { kind: 'ready', classes, pendingCapabilities, teacherHome: { assignedClasses: classes, recentDiscussions, todaySchedule, stats: { totalClasses: classes.length, totalStudents: new Set(rosters.flat().map(member => member.id)).size } } };
      }
      return { kind: 'ready', classes, pendingCapabilities };
    }
    if (routeId === 's.overview' || routeId === 't.overview') {
      const classId = params.classId;
      if (!classId) return { kind: 'unavailable', message: 'Thiếu mã lớp trong đường dẫn.' };
      const [classSummary, posts, classMembers] = await Promise.all([
        readClass(classId, signal),
        session.authenticated(request => request('posts', { pathParams: { classId }, query: { limit: 1 }, signal })).then(value => page(value, item => decodePost(item, current))),
        routeId === 't.overview' ? readClassMembers(classId, signal) : Promise.resolve(undefined),
      ]);
      const latest = posts.items[0];
      return { kind: 'ready', classSummary, classMembers, pendingCapabilities, classOverview: {
        summary: classSummary,
        ...(latest ? { announcement: { id: latest.id, authorName: latest.authorName, authorRole: '', authorInitials: latest.authorName.trim().split(/\s+/).slice(-2).map(part => part[0]).join(''), timeAgo: new Date(latest.createdAt).toLocaleString('vi-VN'), title: 'Bài viết mới nhất', content: latest.content } } : {}),
        recentMaterials: [], upcomingActivities: [],
      } };
    }
    if (routeId === 's.feed' || routeId === 't.feed') {
      const classId = params.classId;
      if (!classId) return { kind: 'unavailable', message: 'Thiếu mã lớp trong đường dẫn.' };
      const [classSummary, posts] = await Promise.all([readClass(classId, signal), readPosts(classId, undefined, signal)]);
      return { kind: 'ready', classSummary, feedPosts: posts.items, feedNextCursor: posts.next_cursor, pendingCapabilities };
    }
    if (routeId === 's.calendar' || routeId === 't.calendar') {
      const classId = params.classId;
      if (!classId) return { kind: 'unavailable', message: 'Thiếu mã lớp trong đường dẫn.' };
      const [classSummary, events] = await Promise.all([readClass(classId, signal), readEvents(classId, undefined, signal)]);
      return { kind: 'ready', classSummary, calendarEvents: events, displayDate: new Date().toISOString(), pendingCapabilities };
    }
    if (routeId === 'account.calendar') {
      if (current.roles.includes('ADMIN')) return { kind: 'unavailable', message: 'Lịch tổng hợp chỉ hiển thị các lớp đang được ghi danh hoặc phân công.' };
      const classes = await readClasses(signal);
      const events = (await Promise.all(classes.map(cls => readEvents(cls.id, cls.name, signal)))).flat();
      return { kind: 'ready', classes, calendarEvents: events, displayDate: new Date().toISOString(), pendingCapabilities };
    }
    if (routeId === 'account.notifications') {
      const [classesById, inbox] = await Promise.all([
        readCachedClassMap(current.id, signal),
        session.authenticated(request => allNotificationPages(request, signal)),
      ]);
      const notifications = inbox.items.map(item => decodeNotification(item, current, classesById));
      return {
        kind: 'ready',
        notifications,
        notificationUnreadCount: inbox.unreadCount,
        notificationNextCursor: inbox.nextCursor,
        pendingCapabilities,
      };
    }
    return { kind: 'unavailable', message: 'Chức năng này chưa khả dụng ở phiên bản hiện tại. Bạn có thể tiếp tục sử dụng lớp học, bảng tin và lịch.' };
  }

  return {
    identity: session.identity,
    classroomReads: { list: readClasses, detail: readClass },
    readClass, readClasses, readClassMembers, readEvents,
    social: {
      listPosts: readPosts,
      listComments: readComments,
      async createPost(classId: string, content: string) {
        const created = await session.authenticated(async request => decodePost(await request('createPost', { pathParams: { classId }, body: { body: content } }), await actor()), true);
        invalidatePrefix(`posts:${classId}:`);
        return created;
      },
      async updatePost(classId: string, postId: string, content: string) {
        const updated = await session.authenticated(async request => decodePost(await request('updatePost', { pathParams: { classId, postId }, body: { body: content } }), await actor()), true);
        invalidatePrefix(`posts:${classId}:`);
        return updated;
      },
      async deletePost(classId: string, postId: string) {
        await session.authenticated(request => request('deletePost', { pathParams: { classId, postId } }), true);
        invalidatePrefix(`posts:${classId}:`);
      },
      async createComment(classId: string, postId: string, content: string) {
        const created = await session.authenticated(async request => decodeComment(await request('createComment', { pathParams: { classId, postId }, body: { body: content } }), postId, await actor()), true);
        invalidatePrefix(`posts:${classId}:`);
        return created;
      },
      async deleteComment(classId: string, postId: string, commentId: string) {
        await session.authenticated(request => request('deleteComment', { pathParams: { classId, postId, commentId } }), true);
        invalidatePrefix(`posts:${classId}:`);
      },
    },
    calendar: {
      async createEvent(event: Omit<CalendarEvent, 'id'>) {
        const classId = event.classId;
        if (!classId) throw new ApiError('VALIDATION_ERROR', 'Hãy chọn lớp trước khi tạo sự kiện.', 422);
        const response = await session.authenticated(request => request('createCalendarEvent', { pathParams: { classId }, body: { title: event.title, description: event.description ?? null, starts_at: toIso(event.start), ends_at: toIso(event.end) } }), true);
        invalidatePrefix(`events:${classId}:`);
        return decodeCalendarEvent(response, event.className);
      },
      async updateEvent(id: string, patch: Partial<CalendarEvent>, classId?: string) {
        if (!classId) throw new ApiError('VALIDATION_ERROR', 'Không xác định được lớp sở hữu sự kiện.', 422);
        const body: Record<string, unknown> = {};
        if (patch.title !== undefined) body.title = patch.title;
        if ('description' in patch) body.description = patch.description?.trim() || null;
        if (patch.start !== undefined) body.starts_at = toIso(patch.start);
        if (patch.end !== undefined) body.ends_at = toIso(patch.end);
        const response = await session.authenticated(request => request('updateCalendarEvent', { pathParams: { classId, eventId: id }, body }), true);
        invalidatePrefix(`events:${classId}:`);
        return decodeCalendarEvent(response, patch.className);
      },
      async deleteEvent(id: string, classId?: string) {
        if (!classId) throw new ApiError('VALIDATION_ERROR', 'Không xác định được lớp sở hữu sự kiện.', 422);
        await session.authenticated(request => request('deleteCalendarEvent', { pathParams: { classId, eventId: id } }), true);
        invalidatePrefix(`events:${classId}:`);
      },
    },
    notifications: {
      async listPage(options?: Parameters<DataAdapter['notifications']['listPage']>[0]) {
        const current = await actor();
        const query: Record<string, string | number | undefined> = {
          limit: options?.limit ?? 20,
          cursor: options?.cursor,
          ...(options?.unreadOnly ? { unread_only: 'true' } : {}),
          ...(options?.classId ? { class_id: options.classId } : {}),
          ...(options?.type ? { type: options.type } : {}),
        };
        const cacheKey = `notifications:${current.id}:${JSON.stringify(query)}`;
        const loader = () => session.authenticated(async request => {
          const [classesById, raw] = await Promise.all([
            readCachedClassMap(current.id),
            request('notifications', { query }),
          ]);
          const source = record(raw);
          if (!Array.isArray(source.items) || typeof source.unread_count !== 'number'
            || !Number.isInteger(source.unread_count) || source.unread_count < 0) return invalid();
          return {
            items: source.items.map(item => decodeNotification(item, current, classesById)),
            unreadCount: source.unread_count,
            nextCursor: optionalString(source.next_cursor) ?? null,
          };
        });
        if (options?.cursor) return loader();
        return cachedRead(cacheKey, NOTIF_TTL_MS, loader);
      },
      async markAsRead(id: string) {
        await session.authenticated(request => request('markNotificationRead', { pathParams: { notificationId: id } }), true);
        invalidatePrefix('notifications:');
      },
      async markAllAsRead() {
        await session.authenticated(request => request('markAllNotificationsRead'), true);
        invalidatePrefix('notifications:');
      },
    },
    workspace: { load: loadWorkspace },
  };
}
