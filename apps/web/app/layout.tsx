import type { ReactNode } from 'react';
import type { Metadata } from 'next';
import { Be_Vietnam_Pro } from 'next/font/google';
import { SessionProvider } from '@/components/session-provider';
import { NotificationBadgeProvider } from '@/components/notification-provider';
import './globals.css';
import '../src/styles/lumi-foundation.css';

const beVietnamPro = Be_Vietnam_Pro({
  subsets: ['latin', 'vietnamese'],
  weight: ['400', '500', '600', '700'],
  display: 'swap',
  variable: '--font-lumi-sans',
});

export const metadata: Metadata = { title: { default: 'Lumi · Học sáng hơn mỗi ngày', template: '%s · Lumi' }, description: 'Không gian học tập phổ thông Lumi' };
export default function RootLayout({ children }: { children: ReactNode }) { return <html lang="vi" className={beVietnamPro.variable}><body><a className="skip-link" href="#main-content">Đến nội dung chính</a><SessionProvider><NotificationBadgeProvider>{children}</NotificationBadgeProvider></SessionProvider></body></html>; }
