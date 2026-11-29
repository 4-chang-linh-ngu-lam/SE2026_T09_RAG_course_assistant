'use client';

import { useEffect, useId, useMemo, useRef, useState } from 'react';
import type { NotificationItem } from '@/lib/domain';
import type { NotificationReadIssue } from '@/lib/notification-read-controller';
import { Icon, StatePanel, ErrorNotice } from '@/components/ui';
import type { CategoryFilter, ClassOption } from './use-notification-state';
import './notification-center.css';

export type NotificationCenterProps = {
  loadState: 'loading' | 'unavailable' | 'ready';
  loadMessage?: string;
  items: readonly Readonly<NotificationItem>[];
  selected: Readonly<NotificationItem> | null;
  filter: 'all' | 'unread';
  categoryFilter: CategoryFilter;
  classFilter: string;
  searchQuery: string;
  categoryCounts: Record<CategoryFilter, number>;
  classOptions: readonly ClassOption[];
  hasActiveFilters: boolean;
  totalCount: number;
  unreadCount: number;
  hasMore: boolean;
  loadingMore: boolean;
  busy: boolean;
  issue: NotificationReadIssue | null;
  snapshotError: string | null;
  accessNotice: string | null;
  sessionReadIds: ReadonlySet<string>;
  onSelect(id: string): void;
  onMarkOnly(id: string): void;
  onFilter(filter: 'all' | 'unread'): void;
  onCategoryFilter(category: CategoryFilter): void;
  onClassFilter(classId: string): void;
  onSearchQuery(query: string): void;
  onClearFilters(): void;
  onLoadMore(): void;
  onNavigate(item: Readonly<NotificationItem>, hrefOverride?: string): void;
  onMarkAll(): void;
  onRetry(): void;
  onReconcile(): void;
  onRefresh(): void;
};

type DateGroupLabel = 'Hôm nay' | 'Hôm qua' | '7 ngày qua' | 'Trước đó';

const CATEGORY_FILTERS: readonly { id: CategoryFilter; label: string }[] = [
  { id: 'ALL', label: 'Tất cả' },
  { id: 'ASSIGNMENT', label: 'Bài tập' },
  { id: 'EXAM', label: 'Kiểm tra' },
  { id: 'MATERIAL', label: 'Tài liệu' },
  { id: 'CLASS', label: 'Lớp học' },
  { id: 'SYSTEM', label: 'Hệ thống' },
];

function parseValidDate(isoString: string | undefined | null): Date | null {
  if (!isoString || typeof isoString !== 'string') return null;
  const date = new Date(isoString);
  return Number.isNaN(date.getTime()) ? null : date;
}

function getValidIsoDateTime(isoString: string): string | undefined {
  const date = parseValidDate(isoString);
  if (!date) return undefined;
  try {
    return date.toISOString();
  } catch {
    return undefined;
  }
}

function vnDateKey(date: Date): string {
  return date.toLocaleDateString('en-CA', { timeZone: 'Asia/Ho_Chi_Minh' });
}

function getDateGroup(isoString: string, todayKey: string, yesterdayKey: string, weekCutoffMs: number): DateGroupLabel {
  const date = parseValidDate(isoString);
  if (!date) return 'Trước đó';
  const key = vnDateKey(date);
  if (key === todayKey) return 'Hôm nay';
  if (key === yesterdayKey) return 'Hôm qua';
  if (date.getTime() >= weekCutoffMs) return '7 ngày qua';
  return 'Trước đó';
}

function formatTimeAgo(isoString: string): string {
  const date = parseValidDate(isoString);
  if (!date) return 'Chưa có thời gian';

  try {
    const now = Date.now();
    const diffMs = now - date.getTime();
    if (diffMs < 60_000) return 'Vừa xong';
    const diffMins = Math.floor(diffMs / 60_000);
    if (diffMins < 60) return `${diffMins} phút trước`;
    const diffHours = Math.floor(diffMs / 3_600_000);
    if (diffHours < 24) {
      const isToday = vnDateKey(new Date()) === vnDateKey(date);
      const timeStr = date.toLocaleTimeString('vi-VN', {
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
        timeZone: 'Asia/Ho_Chi_Minh',
      });
      return isToday ? `${timeStr} hôm nay` : `${diffHours} giờ trước`;
    }
    const diffDays = Math.floor(diffHours / 24);
    if (diffDays === 1) return 'Hôm qua';
    if (diffDays < 7) return `${diffDays} ngày trước`;
    return date.toLocaleDateString('vi-VN', { timeZone: 'Asia/Ho_Chi_Minh' });
  } catch {
    return 'Chưa có thời gian';
  }
}

function formatFullDateTime(isoString: string): string {
  const date = parseValidDate(isoString);
  if (!date) return 'Chưa có thời gian';
  try {
    return date.toLocaleString('vi-VN', {
      timeZone: 'Asia/Ho_Chi_Minh',
      hour: '2-digit',
      minute: '2-digit',
      day: '2-digit',
      month: '2-digit',
      year: 'numeric',
    });
  } catch {
    return 'Chưa có thời gian';
  }
}

function getCategoryLabel(category: NotificationItem['category'], customLabel?: string): string {
  if (customLabel) return customLabel;
  switch (category) {
    case 'ASSIGNMENT':
      return 'Bài tập';
    case 'EXAM':
      return 'Bài kiểm tra';
    case 'MATERIAL':
      return 'Tài liệu học tập';
    case 'CLASS':
      return 'Lớp học';
    case 'SYSTEM':
      return 'Hệ thống';
    default:
      return 'Thông báo';
  }
}

function getCategoryBadgeClass(category: NotificationItem['category']): string {
  switch (category) {
    case 'ASSIGNMENT':
      return 'lumi-notification-badge-assignment';
    case 'EXAM':
      return 'lumi-notification-badge-exam';
    case 'MATERIAL':
      return 'lumi-notification-badge-material';
    case 'CLASS':
      return 'lumi-notification-badge-class';
    case 'SYSTEM':
      return 'lumi-notification-badge-system';
    default:
      return 'lumi-notification-badge-default';
  }
}

function getCategoryIconName(category: NotificationItem['category']): string {
  switch (category) {
    case 'ASSIGNMENT':
      return 'clipboard';
    case 'EXAM':
      return 'edit';
    case 'MATERIAL':
      return 'file';
    case 'CLASS':
      return 'users';
    case 'SYSTEM':
      return 'shield';
    default:
      return 'bell';
  }
}

export function NotificationCenter({
  loadState,
  loadMessage,
  items,
  selected,
  filter,
  categoryFilter,
  classFilter,
  searchQuery,
  categoryCounts,
  classOptions,
  hasActiveFilters,
  totalCount,
  unreadCount,
  hasMore,
  loadingMore,
  busy,
  issue,
  snapshotError,
  accessNotice,
  sessionReadIds,
  onSelect,
  onMarkOnly,
  onFilter,
  onCategoryFilter,
  onClassFilter,
  onSearchQuery,
  onClearFilters,
  onLoadMore,
  onNavigate,
  onMarkAll,
  onRetry,
  onReconcile,
  onRefresh,
}: NotificationCenterProps) {
  const listRegionId = useId();
  const tabsId = useId();
  const detailTitleId = useId();
  const classSelectId = useId();

  const detailHeadingRef = useRef<HTMLHeadingElement>(null);
  const allTabRef = useRef<HTMLButtonElement>(null);
  const unreadTabRef = useRef<HTMLButtonElement>(null);
  const itemRefs = useRef<Map<string, HTMLButtonElement>>(new Map());

  const [mobileDetailOpen, setMobileDetailOpen] = useState(false);

  const prevSelectedIdRef = useRef<string | null>(selected ? selected.id : null);
  const isUserActivatedRef = useRef(false);
  const userActivatedTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (selected && selected.id !== prevSelectedIdRef.current) {
      if (isUserActivatedRef.current) {
        isUserActivatedRef.current = false;
        if (userActivatedTimeoutRef.current !== null) {
          clearTimeout(userActivatedTimeoutRef.current);
          userActivatedTimeoutRef.current = null;
        }
        detailHeadingRef.current?.focus();
      }
      prevSelectedIdRef.current = selected.id;
    } else if (!selected) {
      prevSelectedIdRef.current = null;
      isUserActivatedRef.current = false;
    }
  }, [selected]);

  useEffect(() => {
    return () => {
      if (userActivatedTimeoutRef.current !== null) {
        clearTimeout(userActivatedTimeoutRef.current);
      }
    };
  }, []);

  const groupedItems = useMemo(() => {
    const now = Date.now();
    const todayKey = vnDateKey(new Date(now));
    const yesterdayKey = vnDateKey(new Date(now - 86_400_000));
    const weekCutoffMs = now - 7 * 86_400_000;
    const groups: { label: DateGroupLabel; items: readonly Readonly<NotificationItem>[] }[] = [];
    const byLabel = new Map<DateGroupLabel, Readonly<NotificationItem>[]>();

    for (const item of items) {
      const label = getDateGroup(item.createdAt, todayKey, yesterdayKey, weekCutoffMs);
      let bucket = byLabel.get(label);
      if (!bucket) {
        bucket = [];
        byLabel.set(label, bucket);
        groups.push({ label, items: bucket });
      }
      bucket.push(item);
    }
    return groups;
  }, [items]);

  const handleItemSelect = (id: string) => {
    setMobileDetailOpen(true);
    if (selected?.id === id) {
      detailHeadingRef.current?.focus();
      onSelect(id);
      return;
    }
    isUserActivatedRef.current = true;
    if (userActivatedTimeoutRef.current !== null) {
      clearTimeout(userActivatedTimeoutRef.current);
    }
    userActivatedTimeoutRef.current = setTimeout(() => {
      isUserActivatedRef.current = false;
      userActivatedTimeoutRef.current = null;
    }, 1000);
    onSelect(id);
  };

  const handleTabKeyDown = (e: React.KeyboardEvent<HTMLButtonElement>, currentTab: 'all' | 'unread') => {
    let targetTab: 'all' | 'unread' | null = null;
    if (e.key === 'ArrowRight' || e.key === 'ArrowDown') {
      e.preventDefault();
      targetTab = currentTab === 'all' ? 'unread' : 'all';
    } else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') {
      e.preventDefault();
      targetTab = currentTab === 'unread' ? 'all' : 'unread';
    } else if (e.key === 'Home') {
      e.preventDefault();
      targetTab = 'all';
    } else if (e.key === 'End') {
      e.preventDefault();
      targetTab = 'unread';
    }

    if (targetTab !== null) {
      if (targetTab === 'all') allTabRef.current?.focus();
      else unreadTabRef.current?.focus();
      if (targetTab !== currentTab) onFilter(targetTab);
    }
  };

  const handleListKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (items.length === 0) return;
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
    const active = document.activeElement;
    if (active instanceof HTMLInputElement || active instanceof HTMLSelectElement) return;
    e.preventDefault();
    const currentIndex = selected ? items.findIndex(item => item.id === selected.id) : -1;
    let nextIndex = 0;
    if (e.key === 'ArrowDown') nextIndex = currentIndex < items.length - 1 ? currentIndex + 1 : 0;
    else if (e.key === 'ArrowUp') nextIndex = currentIndex > 0 ? currentIndex - 1 : items.length - 1;
    else if (e.key === 'Home') nextIndex = 0;
    else if (e.key === 'End') nextIndex = items.length - 1;
    const nextItem = items[nextIndex];
    if (nextItem) {
      onSelect(nextItem.id);
      itemRefs.current.get(nextItem.id)?.focus();
    }
  };

  const isMarkAllDisabled = busy || unreadCount === 0 || issue?.outcome === 'unknown';
  const markAllTitle =
    issue?.outcome === 'unknown'
      ? 'Cần đối soát trạng thái đọc trước khi đánh dấu tất cả'
      : unreadCount === 0
        ? 'Không có thông báo chưa đọc'
        : 'Đánh dấu tất cả đã đọc';

  if (loadState === 'loading') {
    return (
      <div className="lumi-notification-container is-loading" aria-busy="true">
        <StatePanel
          busy
          title="Đang tải thông báo…"
          message={loadMessage || 'Đang đồng bộ dữ liệu thông báo từ máy chủ...'}
        />
      </div>
    );
  }

  if (loadState === 'unavailable') {
    return (
      <div className="lumi-notification-container is-unavailable">
        <StatePanel
          title="Dịch vụ thông báo chưa sẵn sàng"
          message={loadMessage || 'Không thể kết nối hoặc tải dữ liệu thông báo lúc này.'}
        >
          <button
            type="button"
            className="button primary lumi-notification-btn-retry"
            onClick={onRefresh}
            disabled={busy}
          >
            <Icon name="refresh" />
            <span>Thử lại</span>
          </button>
        </StatePanel>
      </div>
    );
  }

  return (
    <div
      className={`lumi-notification-container${mobileDetailOpen && selected ? ' is-mobile-detail-open' : ''}`}
    >
      {/* CỘT 1: DANH SÁCH THÔNG BÁO (MASTER) */}
      <section className="lumi-notification-master card" aria-label="Danh sách thông báo">
        <header className="lumi-notification-header">
          <div className="lumi-notification-title-block">
            <div className="lumi-notification-heading-row">
              <h2 className="lumi-notification-heading">Thông báo</h2>
              {unreadCount > 0 && (
                <span className="lumi-notification-unread-pill">{unreadCount} chưa đọc</span>
              )}
            </div>
            <p className="lumi-notification-subtitle muted">
              {unreadCount > 0
                ? `Bạn có ${unreadCount} cập nhật mới cần chú ý`
                : 'Tất cả thông báo đã được cập nhật'}
            </p>
          </div>

          <div className="lumi-notification-header-actions">
            <button
              type="button"
              className="button lumi-notification-btn-refresh"
              onClick={onRefresh}
              disabled={busy}
              title="Làm mới thông báo"
              aria-label="Làm mới thông báo"
            >
              <Icon name="refresh" />
              <span className="lumi-notification-btn-text">Làm mới</span>
            </button>

            <button
              type="button"
              className="button lumi-notification-btn-markall"
              onClick={onMarkAll}
              disabled={isMarkAllDisabled}
              title={markAllTitle}
              aria-label={markAllTitle}
            >
              <Icon name="check" />
              <span>Đọc tất cả</span>
            </button>
          </div>
        </header>

        {/* TÌM KIẾM & BỘ LỌC TABS + LỚP */}
        <div className="lumi-notification-controls">
          <div className="lumi-notification-search-wrap">
            <span className="lumi-notification-search-icon" aria-hidden="true">
              <Icon name="search" />
            </span>
            <input
              type="search"
              className="lumi-notification-search-input"
              placeholder="Tìm theo tiêu đề, nội dung, lớp học…"
              aria-label="Tìm kiếm thông báo"
              value={searchQuery}
              onChange={e => onSearchQuery(e.target.value)}
            />
            {searchQuery.length > 0 && (
              <button
                type="button"
                className="lumi-notification-search-clear"
                aria-label="Xóa từ khóa tìm kiếm"
                onClick={() => onSearchQuery('')}
              >
                <Icon name="close" />
              </button>
            )}
          </div>

          <div className="lumi-notification-tabs-bar">
            <div className="lumi-notification-tabs" role="tablist" aria-label="Bộ lọc trạng thái đọc">
              <button
                ref={allTabRef}
                type="button"
                role="tab"
                id={`${tabsId}-all`}
                aria-selected={filter === 'all'}
                aria-controls={listRegionId}
                tabIndex={filter === 'all' ? 0 : -1}
                className={`lumi-notification-tab ${filter === 'all' ? 'is-active' : ''}`}
                onClick={() => onFilter('all')}
                onKeyDown={e => handleTabKeyDown(e, 'all')}
              >
                <span>Tất cả</span>
                <span className="lumi-notification-count">({totalCount})</span>
              </button>

              <button
                ref={unreadTabRef}
                type="button"
                role="tab"
                id={`${tabsId}-unread`}
                aria-selected={filter === 'unread'}
                aria-controls={listRegionId}
                tabIndex={filter === 'unread' ? 0 : -1}
                className={`lumi-notification-tab ${filter === 'unread' ? 'is-active' : ''}`}
                onClick={() => onFilter('unread')}
                onKeyDown={e => handleTabKeyDown(e, 'unread')}
              >
                <span>Chưa đọc</span>
                <span className="lumi-notification-count">({unreadCount})</span>
                {unreadCount > 0 && <span className="lumi-notification-tab-dot" aria-hidden="true" />}
              </button>
            </div>

            {classOptions.length > 1 && (
              <div className="lumi-notification-class-filter">
                <label htmlFor={classSelectId} className="sr-only">
                  Lọc theo lớp học
                </label>
                <select
                  id={classSelectId}
                  className="lumi-notification-class-select"
                  value={classFilter}
                  onChange={e => onClassFilter(e.target.value)}
                  aria-label="Lọc theo lớp học"
                >
                  <option value="ALL">Mọi lớp ({classOptions.length})</option>
                  {classOptions.map(cls => (
                    <option key={cls.id} value={cls.id}>
                      {cls.name}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>

          <div className="lumi-notification-chips" role="group" aria-label="Lọc theo danh mục">
            {CATEGORY_FILTERS.map(cat => {
              const count = categoryCounts[cat.id] ?? 0;
              const isActive = categoryFilter === cat.id;
              return (
                <button
                  key={cat.id}
                  type="button"
                  aria-pressed={isActive}
                  className={`lumi-notification-chip${isActive ? ' is-active' : ''}`}
                  onClick={() => onCategoryFilter(cat.id)}
                >
                  <span>{cat.label}</span>
                  <span className="lumi-notification-chip-count">{count}</span>
                </button>
              );
            })}
          </div>
        </div>

        {/* KHU VỰC THÔNG BÁO TRẠNG THÁI / LỖI ĐỒNG BỘ */}
        <div className="lumi-notification-alerts-region">
          {busy && (
            <div className="lumi-notification-banner is-busy" role="status" aria-live="polite">
              <span className="loader" aria-hidden="true" />
              <span>Đang xử lý đồng bộ trạng thái đọc...</span>
            </div>
          )}

          {snapshotError && (
            <div className="lumi-notification-banner is-error" role="alert">
              <div className="lumi-notification-banner-content">
                <Icon name="info" />
                <span className="lumi-notification-banner-text">{snapshotError}</span>
              </div>
              <button
                type="button"
                className="button lumi-notification-banner-btn"
                onClick={onRefresh}
                disabled={busy}
              >
                Tải lại
              </button>
            </div>
          )}

          {issue && issue.outcome === 'unknown' && (
            <div className="lumi-notification-banner is-warning" role="alert">
              <div className="lumi-notification-banner-content">
                <Icon name="info" />
                <div className="lumi-notification-banner-text">
                  <strong>Chưa xác định trạng thái đọc:</strong>
                  <p>{issue.message}</p>
                </div>
              </div>
              <button
                type="button"
                className="button lumi-notification-banner-btn"
                onClick={onReconcile}
                disabled={busy}
              >
                Đối soát trạng thái
              </button>
            </div>
          )}

          {issue && issue.outcome === 'rejected' && (
            <div className="lumi-notification-banner is-error" role="alert">
              <div className="lumi-notification-banner-content">
                <Icon name="info" />
                <div className="lumi-notification-banner-text">
                  <strong>Không thể cập nhật trạng thái đọc:</strong>
                  <p>{issue.message}</p>
                </div>
              </div>
              <button
                type="button"
                className="button lumi-notification-banner-btn"
                onClick={onRetry}
                disabled={busy}
              >
                Thử lại
              </button>
            </div>
          )}
        </div>

        {/* DANH SÁCH CUỘN THÔNG BÁO THEO NHÓM NGÀY */}
        <div
          id={listRegionId}
          className="lumi-notification-list-scroll"
          role="list"
          tabIndex={0}
          onKeyDown={handleListKeyDown}
          aria-label={`Danh sách thông báo ${filter === 'unread' ? 'chưa đọc' : 'tất cả'}`}
        >
          {items.length === 0 ? (
            <div className="lumi-notification-empty-list" role="status">
              <div className={`lumi-notification-empty-icon ${filter === 'unread' && !hasActiveFilters ? 'is-success' : ''}`}>
                <Icon name={hasActiveFilters ? 'search' : filter === 'unread' ? 'check' : 'bell'} />
              </div>
              <p className="lumi-notification-empty-title">
                {hasActiveFilters
                  ? 'Không tìm thấy thông báo phù hợp'
                  : filter === 'unread'
                    ? 'Không có thông báo chưa đọc'
                    : 'Bạn chưa có thông báo nào'}
              </p>
              <p className="lumi-notification-empty-text muted">
                {hasActiveFilters
                  ? 'Thử đổi danh mục, lớp học hoặc xóa từ khóa tìm kiếm.'
                  : filter === 'unread'
                    ? 'Bạn đã xem hết các thông báo mới.'
                    : 'Các cập nhật bài tập, kiểm tra và tài liệu từ lớp học sẽ xuất hiện tại đây.'}
              </p>
              {hasActiveFilters && (
                <button
                  type="button"
                  className="button small secondary lumi-notification-btn-clearfilter"
                  onClick={onClearFilters}
                >
                  Xóa bộ lọc
                </button>
              )}
            </div>
          ) : (
            groupedItems.map(group => (
              <div key={group.label} className="lumi-notification-group">
                <div className="lumi-notification-group-label">{group.label}</div>
                {group.items.map(item => {
                  const isSelected = selected?.id === item.id;
                  const isUnread = !item.isRead;
                  const justReadInSession = !isUnread && sessionReadIds.has(item.id);
                  const itemTimeAgo = formatTimeAgo(item.createdAt);
                  const validTimeIso = getValidIsoDateTime(item.createdAt);
                  const timeDescription =
                    itemTimeAgo === 'Chưa có thời gian' ? 'chưa có thời gian' : `gửi lúc ${itemTimeAgo}`;
                  return (
                    <div
                      key={item.id}
                      role="listitem"
                      className={`lumi-notification-listitem ${isSelected ? 'is-selected' : ''} ${isUnread ? 'is-unread' : 'is-read'}`}
                    >
                      <button
                        ref={node => {
                          if (node) itemRefs.current.set(item.id, node);
                          else itemRefs.current.delete(item.id);
                        }}
                        type="button"
                        aria-current={isSelected ? 'true' : undefined}
                        aria-label={`${item.title}, ${isUnread ? 'chưa đọc' : 'đã đọc'}, ${timeDescription}`}
                        className={`lumi-notification-item ${isSelected ? 'is-selected' : ''} ${isUnread ? 'is-unread' : 'is-read'}`}
                        onClick={() => handleItemSelect(item.id)}
                      >
                        <div className="lumi-notification-item-top">
                          <div className="lumi-notification-item-badges">
                            {isUnread && (
                              <span
                                className="lumi-notification-unread-dot"
                                title="Chưa đọc"
                                aria-hidden="true"
                              />
                            )}
                            <span className={`lumi-notification-badge ${getCategoryBadgeClass(item.category)}`}>
                              <Icon name={getCategoryIconName(item.category)} />
                              <span>{getCategoryLabel(item.category, item.categoryLabel)}</span>
                            </span>
                            {item.className && <span className="lumi-notification-class-tag">{item.className}</span>}
                          </div>
                          <time className="lumi-notification-time" dateTime={validTimeIso}>
                            {itemTimeAgo}
                          </time>
                        </div>

                        <span className="lumi-notification-item-title">{item.title}</span>
                        <span className="lumi-notification-item-snippet">{item.content}</span>

                        <div className="lumi-notification-item-footer">
                          <span className={`lumi-notification-status-indicator ${isUnread ? 'is-unread' : 'is-read'}`}>
                            {isUnread ? 'Chưa đọc' : justReadInSession ? 'Vừa đánh dấu đã đọc' : 'Đã đọc'}
                          </span>
                        </div>
                      </button>

                      {isUnread && (
                        <button
                          type="button"
                          className="lumi-notification-quick-read"
                          title="Đánh dấu đã đọc"
                          aria-label={`Đánh dấu đã đọc: ${item.title}`}
                          disabled={busy}
                          onClick={() => onMarkOnly(item.id)}
                        >
                          <Icon name="check" />
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
            ))
          )}

          {hasMore && (
            <div className="lumi-notification-loadmore-wrap">
              <button
                type="button"
                className="button small secondary lumi-notification-btn-loadmore"
                disabled={loadingMore}
                onClick={onLoadMore}
              >
                {loadingMore ? 'Đang tải thêm…' : 'Tải thêm thông báo cũ hơn'}
              </button>
            </div>
          )}
        </div>
      </section>

      {/* CỘT 2: CHI TIẾT THÔNG BÁO (DETAIL) */}
      <section className="lumi-notification-detail card" aria-label="Chi tiết thông báo">
        {selected ? (
          <article className="lumi-notification-detail-article" aria-labelledby={detailTitleId}>
            <div className="lumi-notification-mobile-back-row">
              <button
                type="button"
                className="button small secondary lumi-notification-mobile-back"
                onClick={() => setMobileDetailOpen(false)}
              >
                <Icon name="arrow" />
                <span>Quay lại danh sách</span>
              </button>
            </div>

            <header className="lumi-notification-detail-header">
              <div className="lumi-notification-detail-meta-left">
                <span className={`lumi-notification-badge ${getCategoryBadgeClass(selected.category)}`}>
                  <Icon name={getCategoryIconName(selected.category)} />
                  <span>{getCategoryLabel(selected.category, selected.categoryLabel)}</span>
                </span>
                {selected.className && (
                  <span className="lumi-notification-class-badge">{selected.className}</span>
                )}
                <span className={`lumi-notification-status-badge ${!selected.isRead ? 'is-unread' : 'is-read'}`}>
                  {!selected.isRead && <span className="lumi-notification-unread-dot" aria-hidden="true" />}
                  {!selected.isRead ? 'Chưa đọc' : 'Đã đọc'}
                </span>
              </div>
              <div className="lumi-notification-detail-meta-right">
                <time className="lumi-notification-detail-date" dateTime={getValidIsoDateTime(selected.createdAt)}>
                  {formatFullDateTime(selected.createdAt)}
                </time>
                {!selected.isRead && (
                  <button
                    type="button"
                    className="button small secondary"
                    disabled={busy}
                    onClick={() => onMarkOnly(selected.id)}
                  >
                    <Icon name="check" />
                    <span>Đánh dấu đã đọc</span>
                  </button>
                )}
              </div>
            </header>

            <h2
              id={detailTitleId}
              ref={detailHeadingRef}
              tabIndex={-1}
              className="lumi-notification-detail-title"
            >
              {selected.title}
            </h2>

            <dl className="lumi-notification-meta-grid">
              <div className="lumi-notification-meta-cell">
                <dt>Danh mục</dt>
                <dd>{getCategoryLabel(selected.category, selected.categoryLabel)}</dd>
              </div>
              <div className="lumi-notification-meta-cell">
                <dt>Thời gian nhận</dt>
                <dd>{formatFullDateTime(selected.createdAt)} ({formatTimeAgo(selected.createdAt)})</dd>
              </div>
              {selected.className && (
                <div className="lumi-notification-meta-cell">
                  <dt>Lớp học liên quan</dt>
                  <dd>{selected.className}</dd>
                </div>
              )}
              <div className="lumi-notification-meta-cell">
                <dt>Trạng thái</dt>
                <dd>{!selected.isRead ? 'Chưa đọc' : sessionReadIds.has(selected.id) ? 'Vừa đánh dấu đã đọc' : 'Đã đọc'}</dd>
              </div>
            </dl>

            <div className="lumi-notification-detail-body">
              <p>{selected.content}</p>
            </div>

            {selected.actionHint && (
              <div className="lumi-notification-hint-box">
                <Icon name="info" />
                <p>{selected.actionHint}</p>
              </div>
            )}

            {accessNotice && (
              <div className="lumi-notification-access-notice">
                <ErrorNotice message={accessNotice} />
              </div>
            )}

            {(selected.targetHref || selected.secondaryHref) && (
              <div className="lumi-notification-detail-actions">
                {selected.targetHref && (
                  <button
                    type="button"
                    className="button primary lumi-notification-btn-navigate"
                    onClick={() => onNavigate(selected, selected.targetHref)}
                  >
                    <span>{selected.targetLabel || 'Mở nội dung liên quan'}</span>
                    <Icon name="chevronRight" />
                  </button>
                )}
                {selected.secondaryHref && (
                  <button
                    type="button"
                    className="button secondary lumi-notification-btn-navigate"
                    onClick={() => onNavigate(selected, selected.secondaryHref)}
                  >
                    <span>{selected.secondaryLabel || 'Xem thêm'}</span>
                    <Icon name="chevronRight" />
                  </button>
                )}
              </div>
            )}
          </article>
        ) : (
          <div className="lumi-notification-detail-empty" role="region" aria-label="Chi tiết thông báo">
            <div className="lumi-notification-empty-icon">
              <Icon name="bell" />
            </div>
            <h2 className="lumi-notification-empty-title">Chi tiết thông báo</h2>
            <p className="lumi-notification-empty-text muted">
              Chọn một thông báo từ danh sách để xem đầy đủ nội dung và mở liên kết nhanh.
            </p>
          </div>
        )}
      </section>
    </div>
  );
}
