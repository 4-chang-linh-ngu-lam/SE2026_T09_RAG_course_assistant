'use client';

import { useEffect, useId, useRef, useState } from 'react';
import { usePathname } from 'next/navigation';
import type { NotificationItem, User } from '@/lib/domain';
import { canOpenRoute, matchRoute } from '@/lib/navigation';
import { Icon } from './ui';
import { NavigationLink as Link } from './navigation-link';
import { useGuardedRouter as useRouter } from './unsaved-changes';
import { useNotificationBadge } from './notification-provider';
import './notification-bell.css';

function formatRelativeTime(isoString: string): string {
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return 'Vừa xong';
  const diffMs = Date.now() - date.getTime();
  if (diffMs < 60_000) return 'Vừa xong';
  const mins = Math.floor(diffMs / 60_000);
  if (mins < 60) return `${mins} phút trước`;
  const hours = Math.floor(diffMs / 3_600_000);
  if (hours < 24) return `${hours} giờ trước`;
  const days = Math.floor(hours / 24);
  if (days === 1) return 'Hôm qua';
  if (days < 7) return `${days} ngày trước`;
  return date.toLocaleDateString('vi-VN', { timeZone: 'Asia/Ho_Chi_Minh' });
}

function categoryIcon(category: NotificationItem['category']): string {
  switch (category) {
    case 'ASSIGNMENT':
      return 'clipboard';
    case 'EXAM':
      return 'edit';
    case 'MATERIAL':
      return 'file';
    case 'CLASS':
      return 'users';
    default:
      return 'shield';
  }
}

export function NotificationBell({ user }: { user: User }) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const dialogId = useId();
  const pathname = usePathname();
  const router = useRouter();
  const { unreadCount, recentItems, loading, busy, error, refresh, markOneRead, markAllRead } =
    useNotificationBadge();

  useEffect(() => {
    setOpen(false);
  }, [pathname]);

  useEffect(() => {
    if (!open) return;
    void refresh();

    const onPointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open, refresh]);

  async function handleItemClick(item: Readonly<NotificationItem>) {
    if (!item.isRead) {
      await markOneRead(item.id);
    }
    setOpen(false);
    if (item.targetHref) {
      const route = matchRoute(item.targetHref);
      if (route && canOpenRoute(route, user.roles)) {
        router.push(item.targetHref);
        return;
      }
    }
    router.push(`/notifications?selected=${encodeURIComponent(item.id)}`);
  }

  const badgeText = unreadCount > 99 ? '99+' : String(unreadCount);
  const label = unreadCount > 0 ? `Thông báo (${unreadCount} chưa đọc)` : 'Thông báo';

  return (
    <div className="notif-bell-wrap" ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className={`icon-button notif-bell-trigger${open ? ' is-open' : ''}`}
        aria-label={label}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? dialogId : undefined}
        onClick={() => setOpen(prev => !prev)}
      >
        <Icon name="bell" />
        {unreadCount > 0 && (
          <span className="notif-bell-badge" aria-hidden="true">
            {badgeText}
          </span>
        )}
      </button>

      {open && (
        <div
          id={dialogId}
          className="notif-popover"
          role="dialog"
          aria-label="Thông báo gần đây"
        >
          <header className="notif-popover-header">
            <div className="notif-popover-title-row">
              <strong>Thông báo</strong>
              {unreadCount > 0 && (
                <span className="notif-popover-count">{unreadCount} chưa đọc</span>
              )}
            </div>
            <div className="notif-popover-actions">
              <button
                type="button"
                className="notif-popover-icon-btn"
                title="Làm mới"
                aria-label="Làm mới thông báo"
                disabled={busy}
                onClick={() => void refresh()}
              >
                <Icon name="refresh" />
              </button>
              <button
                type="button"
                className="notif-popover-markall"
                disabled={busy || unreadCount === 0}
                onClick={() => void markAllRead()}
              >
                Đánh dấu tất cả đã đọc
              </button>
            </div>
          </header>

          {error && (
            <div className="notif-popover-error" role="alert">
              <span>{error}</span>
            </div>
          )}

          <div className="notif-popover-list">
            {loading && recentItems.length === 0 ? (
              <div className="notif-popover-empty" role="status">
                <span className="loader" aria-hidden="true" />
                <span>Đang tải thông báo…</span>
              </div>
            ) : recentItems.length === 0 ? (
              <div className="notif-popover-empty">
                <Icon name="bell" />
                <p>Chưa có thông báo nào</p>
                <small>Các cập nhật về bài tập, kiểm tra và lớp học sẽ hiển thị tại đây.</small>
              </div>
            ) : (
              recentItems.map(item => (
                <button
                  key={item.id}
                  type="button"
                  className={`notif-popover-item${item.isRead ? ' is-read' : ' is-unread'}`}
                  onClick={() => void handleItemClick(item)}
                >
                  <span
                    className={`notif-popover-cat-icon is-${item.category.toLowerCase()}`}
                    aria-hidden="true"
                  >
                    <Icon name={categoryIcon(item.category)} />
                  </span>
                  <span className="notif-popover-item-body">
                    <span className="notif-popover-item-top">
                      <span className="notif-popover-item-title">{item.title}</span>
                      {!item.isRead && <span className="notif-popover-dot" title="Chưa đọc" />}
                    </span>
                    <span className="notif-popover-item-snippet">{item.content}</span>
                    <span className="notif-popover-item-meta">
                      {item.className && (
                        <span className="notif-popover-class">{item.className}</span>
                      )}
                      <span>{formatRelativeTime(item.createdAt)}</span>
                    </span>
                  </span>
                </button>
              ))
            )}
          </div>

          <footer className="notif-popover-footer">
            <Link
              href="/notifications"
              className="notif-popover-viewall"
              onClick={() => setOpen(false)}
            >
              <span>Xem tất cả thông báo</span>
              <Icon name="chevronRight" />
            </Link>
          </footer>
        </div>
      )}
    </div>
  );
}
