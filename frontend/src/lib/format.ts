export function cn(...tokens: Array<string | false | null | undefined>) {
  return tokens.filter(Boolean).join(' ');
}

export function formatDateTime(value?: string | null) {
  if (!value) return '—';
  try {
    return new Intl.DateTimeFormat('vi-VN', {
      dateStyle: 'short',
      timeStyle: 'short',
    }).format(new Date(value));
  } catch {
    return value;
  }
}

export function truncate(value: string, max = 80) {
  return value.length > max ? `${value.slice(0, max)}…` : value;
}

export function prettyStatus(status: string) {
  const map: Record<string, string> = {
    pending: 'Chờ xử lý',
    processing: 'Đang xử lý',
    ready: 'Sẵn sàng',
    failed: 'Thất bại',
    archived: 'Lưu trữ',
    answered: 'Đã trả lời',
    insufficient_context: 'Thiếu ngữ cảnh',
    needs_clarification: 'Cần làm rõ',
    error: 'Lỗi',
    reviewed: 'Đã xem',
    dismissed: 'Bỏ qua',
    resolved: 'Đã xử lý',
    approved: 'Đã duyệt',
    queued: 'Đã xếp hàng',
    linked_existing: 'Liên kết tài liệu cũ',
    blocked: 'Bị chặn',
  };
  return map[status] ?? status;
}
