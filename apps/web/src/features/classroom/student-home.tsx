'use client';
import Link from '@/components/available-link';
import type { RouteDefinition } from '@/config/routes';
import { routeHref } from '@/config/routes';
import { dataMode } from '@/lib/data';
import { isRouteAvailable } from '@/lib/route-availability';
import type { WorkspaceData } from '@/lib/domain';
import { StatePanel, Icon } from '@/components/ui';
import { LumiMascot } from '@/components/lumi-mascots';

type Props = {
  route: RouteDefinition;
  data: WorkspaceData | null;
  reload(): void;
};

export function StudentHomeFeature({ route: _route, data, reload }: Props) {
  if (!data) {
    return <StatePanel busy title="Đang tải dữ liệu trang chủ…" />;
  }

  if (data.kind === 'unavailable') {
    return (
      <StatePanel
        title="Dịch vụ lớp học trực tiếp chưa sẵn sàng"
        message={data.message}
      >
        <button className="button" onClick={reload}>
          Thử lại
        </button>
      </StatePanel>
    );
  }

  if (data.kind === 'empty') {
    return (
      <StatePanel
        title="Chưa có dữ liệu học tập"
        message={data.message}
      />
    );
  }

  const overview = data.studentHome;
  const activeClasses = overview?.activeClasses ?? data.classes ?? [];
  const upcomingTasks = overview?.upcomingTasks ?? [];
  const recentStudies = overview?.recentStudies ?? [];
  const tutorSuggestions = overview?.tutorSuggestions ?? [];

  return (
    <div className="student-home-container">
      {/* Active Classes Grid */}
      <section className="home-section">
        <div className="section-header">
          <div>
            <h2>Lớp học của tôi</h2>
          </div>
          <Link className="button secondary" href="/student/classes">
            Tất cả lớp ({activeClasses.length})
          </Link>
        </div>

        {activeClasses.length === 0 ? (
          <div className="card empty-card lumi-empty-companion">
            <LumiMascot variant="owl" size={76} />
            <p className="muted">Bạn chưa tham gia lớp học nào.</p>
          </div>
        ) : (
          <div className="class-grid">
            {activeClasses.map(cls => (
              <article key={cls.id} className="card class-card student-class-card">
                <div className="class-card-top">
                  <div className="class-card-ident">
                    <span className="class-card-emblem" aria-hidden="true">
                      <Icon name="book" />
                    </span>
                    {cls.code && <span className="tag primary">{cls.code}</span>}
                  </div>
                  {typeof cls.studentCount === 'number' && (
                    <span className="muted small">{cls.studentCount} học sinh</span>
                  )}
                </div>
                <h3>{cls.name}</h3>
                <p className="muted text-sm">{cls.teacherName ?? cls.metadata}</p>
                <div className="class-card-actions">
                  <Link
                    className="button primary"
                    href={routeHref('s.overview', { classId: cls.id }) ?? `/student/classes/${cls.id}/overview`}
                  >
                    Vào lớp <Icon name="chevronRight" />
                  </Link>
                  {isRouteAvailable('s.tutor', dataMode) && (
                    <Link
                      className="button secondary small class-card-ai-btn"
                      href={routeHref('s.tutor', { classId: cls.id }) ?? `/student/classes/${cls.id}/tutor`}
                    >
                      <Icon name="sparkles" />
                      <span>Hỏi Lumi</span>
                    </Link>
                  )}
                </div>
              </article>
            ))}
          </div>
        )}
      </section>

      {/* Two Column Layout: Upcoming Tasks & Recent Studies */}
      {(!data.pendingCapabilities?.includes('Learning') || !data.pendingCapabilities?.includes('Document')) && (      <div className="home-two-col">
        {/* Upcoming Tasks */}
        <section className="home-section">
          <div className="section-header">
            <div>
              <h2>Nhiệm vụ sắp tới</h2>
            </div>
            <Link className="link-button" href="/calendar">
              Mở lịch <Icon name="chevronRight" />
            </Link>
          </div>

          <div className="task-list">
            {upcomingTasks.length === 0 ? (
              <div className="card empty-card lumi-empty-companion">
                <LumiMascot variant="cat" size={76} />
                <p className="muted">{data.pendingCapabilities?.includes('Learning') ? 'Bài tập sẽ xuất hiện khi hệ thống học tập sẵn sàng.' : 'Tuyệt vời! Bạn chưa có hạn nộp nào sắp tới.'}</p>
              </div>
            ) : (
              upcomingTasks.map(task => (
                <article key={task.id} className={`card task-item-card task-type-${task.type.toLowerCase()}`}>
                  <div className="task-item-main">
                    <div className="task-item-header">
                      <span className={`tag ${task.type === 'EXAM' ? 'danger' : 'info'}`}>
                        {task.type === 'EXAM' ? 'Kiểm tra' : task.type === 'ASSIGNMENT' ? 'Bài tập' : 'Tài liệu'}
                      </span>
                      <span className="days-left-badge">{task.daysLeftLabel}</span>
                    </div>
                    <h3>{task.title}</h3>
                    <p className="muted text-sm">{task.className} · {task.dueDetail}</p>
                  </div>
                  <div className="task-item-action">
                    <Link className="button secondary small" href={task.href}>
                      {task.actionLabel}
                    </Link>
                  </div>
                </article>
              ))
            )}
          </div>
        </section>

        {/* Recent Studies & Tutor Widget */}
        <div className="home-side-col">
          {/* Recent Studies */}
          <section className="home-section">
            <div className="section-header">
              <div>
                <h2>Tiến độ gần đây</h2>
              </div>
            </div>

            <div className="study-list">
              {recentStudies.length === 0 ? (
                <div className="card empty-card lumi-empty-companion">
                  <LumiMascot variant="owl" size={72} />
                  <p className="muted">{data.pendingCapabilities?.includes('Learning') ? 'Tiến độ học tập tạm thời chưa cập nhật.' : 'Chưa có hoạt động học tập gần đây.'}</p>
                </div>
              ) : (
                recentStudies.map(study => (
                  <article key={study.id} className="card study-item-card">
                    <div className="study-item-info">
                      <h3>{study.title}</h3>
                      <p className="muted text-sm">{study.className}</p>
                    </div>
                    <div className="progress-bar-container">
                      <div
                        className="progress-bar-track"
                        role="progressbar"
                        aria-valuenow={study.progressPercent}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-label={`Tiến độ ${study.title}`}
                      >
                        <div
                          className="progress-bar-fill"
                          style={{ width: `${study.progressPercent}%` }}
                        />
                      </div>
                      <span className="progress-bar-text">{study.progressText}</span>
                    </div>
                    {study.extraNote && (
                      <p className="muted text-xs">{study.extraNote}</p>
                    )}
                    <Link className="link-button text-sm" href={study.href}>
                      {study.actionLabel} →
                    </Link>
                  </article>
                ))
              )}
            </div>
          </section>

          {/* Lumi Tutor Quick Assistant */}
          {isRouteAvailable('s.tutor', dataMode) && (tutorSuggestions.length > 0 || activeClasses.length > 0) && (
            <section className="home-section">
              <article className="card lumi-assistant-card">
                <div className="lumi-card-header" style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
                  <LumiMascot variant="fox" size={56} />
                  <div>
                    <span className="lumi-badge"><Icon name="sparkles" /> Hỏi Lumi nhanh</span>
                    <p className="muted text-sm">Chọn lớp để hỏi bài ngay</p>
                  </div>
                </div>
                <ul className="tutor-suggestion-list">
                  {(tutorSuggestions.length > 0
                    ? tutorSuggestions
                    : activeClasses.slice(0, 3).map(cls => ({
                        classId: cls.id,
                        prompt: `Hỏi Lumi trong lớp ${cls.name}`,
                      }))
                  ).map((item, idx) => {
                    if (!item.classId) return null;
                    return (
                      <li key={idx}>
                        <Link
                          className="tutor-suggestion-pill"
                          href={routeHref('s.tutor', { classId: item.classId }) ?? `/student/classes/${item.classId}/tutor`}
                        >
                          <Icon name="sparkles" />
                          <span>{item.prompt}</span>
                        </Link>
                      </li>
                    );
                  })}
                </ul>
              </article>
            </section>
          )}
        </div>
      </div>)}
      {data.pendingCapabilities?.includes('Learning') && data.pendingCapabilities?.includes('Document') && isRouteAvailable('s.tutor', dataMode) && (tutorSuggestions.length > 0 || activeClasses.length > 0) && (
        <section className="home-section">
          <article className="card lumi-assistant-card">
            <div className="lumi-card-header" style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
              <LumiMascot variant="fox" size={56} />
              <div>
                <span className="lumi-badge"><Icon name="sparkles" /> Hỏi Lumi nhanh</span>
                <p className="muted text-sm">Chọn lớp để hỏi bài ngay</p>
              </div>
            </div>
            <ul className="tutor-suggestion-list">
              {(tutorSuggestions.length > 0
                ? tutorSuggestions
                : activeClasses.slice(0, 3).map(cls => ({
                    classId: cls.id,
                    prompt: `Hỏi Lumi trong lớp ${cls.name}`,
                  }))
              ).map((item, idx) => {
                if (!item.classId) return null;
                return (
                  <li key={idx}>
                    <Link
                      className="tutor-suggestion-pill"
                      href={routeHref('s.tutor', { classId: item.classId }) ?? `/student/classes/${item.classId}/tutor`}
                    >
                      <Icon name="sparkles" />
                      <span>{item.prompt}</span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          </article>
        </section>
      )}
    </div>
  );
}
