'use client';
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { usePathname } from 'next/navigation';
import { adapter, dataMode } from '@/lib/data';
import type { Login, User } from '@/lib/domain';
import { errorMessage } from '@/lib/api/errors';
import { draftStore } from '@/lib/draft-store';
import { onAuthenticationLost } from '@/lib/auth-events';
type Session = { status: 'loading' | 'signed-out' | 'authenticated' | 'unavailable'; user: User | null; error: string | null };
type Value = Session & { login(input: Login): Promise<User>; logout(all?: boolean): Promise<void>; reload(): Promise<void>; saveProfile(name: string | null): Promise<void> };
const Context = createContext<Value | null>(null);
const PUBLIC_AUTH_PATHS = ['/login', '/activate', '/recover', '/reset-password', '/staff/invitation'];
export function SessionProvider({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [session, setSession] = useState<Session>({ status: 'loading', user: null, error: null });
  const statusRef = useRef<Session['status']>('loading');
  statusRef.current = session.status;
  const generation = useRef(0);
  const install = useCallback((user: User | null) => {
    draftStore.bindActor(user?.id ?? null);
    const next: Session = user?.status === 'ACTIVE' ? { status: 'authenticated', user, error: null } : { status: 'signed-out', user: null, error: null };
    statusRef.current = next.status;
    setSession(next);
  }, []);
  const reload = useCallback(async () => {
    const id = ++generation.current;
    statusRef.current = 'loading';
    setSession({ status: 'loading', user: null, error: null });
    try { const user = await adapter.identity.restore(); if (id === generation.current) install(user?.status === 'ACTIVE' ? user : null); }
    catch (error) {
      if (id === generation.current) {
        draftStore.bindActor(null);
        statusRef.current = 'unavailable';
        const isUnknownPost = error && typeof error === 'object' && 'outcome' in error && (error as { outcome?: string }).outcome === 'unknown';
        setSession({
          status: 'unavailable',
          user: null,
          error: isUnknownPost ? 'Chưa kết nối được máy chủ xác thực. Vui lòng thử lại hoặc đăng nhập.' : errorMessage(error),
        });
      }
    }
  }, [install]);
  useEffect(() => {
    return onAuthenticationLost(() => { generation.current++; install(null); });
  }, [install]);
  useEffect(() => {
    const isPublicAuth = Boolean(pathname && PUBLIC_AUTH_PATHS.some(prefix => pathname === prefix || pathname.startsWith(`${prefix}/`)));
    if (isPublicAuth) {
      if (statusRef.current !== 'signed-out') {
        generation.current++;
        install(null);
      }
      return;
    }
    if (statusRef.current !== 'authenticated') {
      void reload();
    }
  }, [reload, install, pathname]);
  async function login(input: Login) {
    const id = ++generation.current;
    const user = await adapter.identity.login(input);
    if (id !== generation.current || user.status !== 'ACTIVE') throw new Error('Session changed');
    install(user); return user;
  }
  async function logout(all = false) {
    const id = ++generation.current;
    // Invalidate draft writers before React unmounts their previous session.
    draftStore.bindActor(null);
    try { await (all ? adapter.identity.logoutAll() : adapter.identity.logout()); }
    finally { if (id === generation.current) install(null); }
  }
  async function saveProfile(name: string | null) {
    const id = generation.current;
    const user = await adapter.identity.updateProfile(name);
    if (id === generation.current) install(user);
  }
  return <Context.Provider value={{ ...session, login, logout, reload, saveProfile }}>
    {children}
    {dataMode === 'mock' && <aside className="preview-bar" role="status">Bản xem thử · dữ liệu mẫu · thay đổi không được gửi đến máy chủ</aside>}
  </Context.Provider>;
}
export function useSession() { const value = useContext(Context); if (!value) throw new Error('SessionProvider required'); return value; }
