import axios from 'axios';
export function errorMessage(error: unknown): string {
  if (axios.isAxiosError(error)) {
    const detail = error.response?.data?.detail;
    if (typeof detail === 'string') return detail;
    if (detail != null) return JSON.stringify(detail).slice(0, 500);
    if (error.response?.status === 401) return 'Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.';
    if (error.response?.status === 403) return 'Tài khoản không có quyền thực hiện.';
    if (error.response?.status === 404) return 'Không tìm thấy dữ liệu.';
    return error.message;
  }
  return error instanceof Error ? error.message : 'Đã xảy ra lỗi không xác định.';
}
