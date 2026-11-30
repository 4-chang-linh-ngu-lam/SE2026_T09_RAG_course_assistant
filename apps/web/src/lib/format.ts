export function actorInitials(name: string | null | undefined): string {
  if (!name) return 'L';
  const tokens = name
    .trim()
    .split(/\s+/)
    .map(token => token.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, ''))
    .filter(token => /^\p{L}/u.test(token));
  if (tokens.length >= 2) {
    return `${tokens[0][0] ?? ''}${tokens[tokens.length - 1][0] ?? ''}`.toUpperCase() || 'L';
  }
  if (tokens.length === 1) {
    return tokens[0].slice(0, 2).toUpperCase() || 'L';
  }
  const fallback = name.trim().replace(/[^\p{L}\p{N}]/gu, '');
  return fallback.slice(0, 2).toUpperCase() || 'L';
}

export function formatDateTimeVi(value: string | null | undefined): string {
  if (!value) return '';
  if (!/\d{4}-\d{2}-\d{2}T/.test(value)) return value;
  const parsed = Date.parse(value);
  if (!Number.isFinite(parsed)) return value;
  return new Date(parsed).toLocaleString('vi-VN', {
    hour12: false,
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}
