import { cookies } from 'next/headers';
import { redirect } from 'next/navigation';
import { SessionRedirect } from '@/components/session-redirect';

export default async function Home() {
  const store = await cookies();
  if (store.get('lumi_session')?.value !== '1') {
    redirect('/login');
  }
  return <SessionRedirect/>;
}
