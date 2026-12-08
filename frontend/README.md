# TNUT AI Assistant Frontend v2.0

**React 18 · TypeScript · Vite 5 · Axios · Lucide Icons · Responsive Liquid Glass UI**

Phiên bản này dùng dữ liệu thật của FastAPI. Không cần thay Backend/migration hoặc Task Scheduler để chạy frontend trong chế độ dev.

## Các màn hình

| Màn hình | URL | API chính |
|---|---|---|
| Chatbot sinh viên | `/chat` | `/chat/sessions`, `/chat/ask`, lịch sử, feedback |
| Đăng nhập admin | `/admin/login` | `/auth/login`, `/auth/me` |
| Dashboard biểu đồ động | `/admin/dashboard` | `/admin/statistics/overview`, `/daily`, `/feedback/overview`, `/admin/web-review/summary`, `/unanswered` |
| Kho tài liệu | `/admin/documents` | CRUD, upload, process, activate/deactivate, archive |
| Review Inbox | `/admin/web-review` | Review, approve ingest/version |
| RAG Publication | `/admin/publication` | Preview, publish, withdraw, versions, history |
| Đánh giá thấp | `/admin/feedback` | `/admin/statistics/feedback/low-rated` |
| Câu hỏi thiếu ngữ cảnh | `/admin/unanswered` | `/admin/statistics/unanswered` |

### Biểu đồ có động không?

**Có**. Dashboard lấy số liệu từ PostgreSQL qua FastAPI ngay khi mở trang, khi đổi bộ lọc thời gian, khi bấm Làm mới và **tự tải lại mỗi 30 giây khi tab đang hiển thị**. Biểu đồ phân bố đánh giá ở trang Feedback cũng tự tải lại sau 30 giây. Dữ liệu không được nhúng cứng và không có dữ liệu mock. Đây là **polling** (gần thời gian thực), không phải kết nối WebSocket hay push tức thời.

Grafana/Prometheus là tùy chọn **giám sát hạ tầng** (CPU, RAM, PostgreSQL, uptime worker, thời gian API). Không cần Grafana cho biểu đồ phản hồi hiện tại.

## Cài đặt trên Windows

Yêu cầu Node.js bản LTS và npm, Python venv của Backend có sẵn.

Đặt thư mục:

```text
D:\1. Đồ án tốt nghiệp 2026\tnut-ai-assistant\
  backend\
  frontend\
```

**Bước 1 — Giải nén:** sao chép toàn bộ nội dung `frontend` của ZIP này vào thư mục `frontend` cạnh `backend`. Không chép vào `backend`.

**Bước 2 — Mở CMD thứ nhất, chạy Backend:**

```bat
cd /d "D:\1. Đồ án tốt nghiệp 2026\tnut-ai-assistant\backend"
.venv\Scripts\activate
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

**Bước 3 — Mở CMD thứ hai, cài và chạy Frontend:**

```bat
cd /d "D:\1. Đồ án tốt nghiệp 2026\tnut-ai-assistant\frontend"
npm install
npm run build
npm run dev
```

Sau đó mở:
- Chat: http://localhost:5173/chat
- Admin: http://localhost:5173/admin/login

**Quan trọng:** kiểm tra `npm run build` đạt trước khi thử thao tác dữ liệu thật. Nếu có lỗi build, gửi nguyên log để sửa. `node_modules` không nằm trong ZIP.

## Cách gọi API, CORS và môi trường

Frontend mặc định gọi `/api/*` cùng origin. `vite.config.ts` chuyển `/api/*` sang FastAPI `http://127.0.0.1:8000/*`. Do đó khi chạy dev bằng Vite proxy **không cần bổ sung CORS** vào Backend.

`.env.example`:

```env
VITE_API_BASE_URL=/api
```

Để đổi Backend sang một máy khác trong quá trình dev, thay `target` trong `vite.config.ts` hoặc cấu hình reverse proxy. **Không điền JWT secret, DB password, khóa LLM hay credentials vào `VITE_*`**.

## Kiểm thử trên điện thoại

Chỉ dùng cho mạng LAN tin cậy, không đưa Vite ra Internet công khai.

1. Để Backend chạy trên PC ở `127.0.0.1:8000` như trên.
2. Ở CMD Frontend chạy:

```bat
npm run dev:lan
```

3. Dùng `ipconfig` trên Windows tìm IPv4 LAN của PC, ví dụ `192.168.1.10` (chỉ là ví dụ).
4. Cho PC và điện thoại cùng Wi-Fi, mở `http://192.168.1.10:5173/chat` (thay IP bằng IP thật của PC).
5. Nếu không mở được, kiểm tra Windows Firewall có cho phép TCP 5173 trên **Private network** hay không. Chỉ bật quyền trong mạng tin cậy.
6. Kiểm tra tiếp `/admin/login`, menu trượt, dashboard, các bảng thành thẻ và các hộp xác nhận.

Vite proxy thực thi trên PC nên điện thoại vẫn gọi được FastAPI `127.0.0.1:8000` thông qua `/api` cùng origin, không cần mở cổng 8000 cho LAN.

## Lưu ý quan trọng về quyền và kiểm duyệt

- **Toggle màu xanh/trắng** trong Kho tài liệu chỉ dùng API activate/deactivate cho tài liệu thủ công. Tài liệu Web dùng **RAG Publication** riêng.
- `approve-ingest`, `approve-version` và `publish` **không tự tích các ô xác nhận**. Người quản trị phải kiểm tra văn bản và tự xác nhận.
- Publish yêu cầu chọn rõ `general` hay `specific`; specific phải có năm học/khóa/nhóm ngành. Thay phiên bản active chỉ xảy ra khi Admin bật xác nhận riêng.
- Archive là lưu trữ mềm, không xóa vật lý.
- Token quản trị và token phiên chat lưu trong `sessionStorage` (không lưu vào mã nguồn hoặc `.env`). Khi triển khai domain công khai cần rà soát bảo mật và cân nhắc session cookie HttpOnly/SameSite cho admin.
- API Review Inbox hiện giới hạn tối đa **200 hồ sơ/lượt** theo Backend; Frontend không giả lập phân trang server chưa hỗ trợ. Khi dữ liệu vượt 200 cần thêm `offset` vào API.

## Kiểm thử nhanh

- `npm run build` chạy thành công.
- `/chat`: tạo session, hỏi đáp, xem nguồn, đánh giá.
- `/admin/login`: đăng nhập đúng JWT.
- `/admin/dashboard`: biểu đồ số câu hỏi đổi theo 7/30/90 ngày; số liệu từ API, tự làm mới sau 30s.
- `/admin/feedback`: xem biểu đồ sao và danh sách phản hồi thấp.
- `/admin/unanswered`: xem câu hỏi thiếu ngữ cảnh, chuyển trang.
- `/admin/documents`: tìm tài liệu, chọn tài liệu thủ công ready/scope hợp lệ; thử gạt và xác nhận (chỉ với tài liệu thử nghiệm). Tài liệu Web chuyển sang RAG Publication.
- `/admin/web-review`: xem nguồn và SHA, mọi ô xác nhận phải tự tick.
- `/admin/publication?documentId=...`: preview, chọn phạm vi, kiểm duyệt, publish/withdraw trên tài liệu thử nghiệm, xác nhận lịch sử.
- Giao diện điện thoại ở Chrome DevTools hoặc điện thoại thật: chiều rộng 360, 390, 768, 1024px.

## Chuẩn bị đưa lên domain (giai đoạn sau)

Frontend v2 này **chưa được triển khai Internet**. Sau khi nghiệm thu frontend, nên dùng VPS/domain/HTTPS, reverse proxy Nginx hoặc Caddy để phục vụ bản `dist` và định tuyến `/api/` đến FastAPI; PostgreSQL không mở cổng công khai. Cần thêm HTTPS, backup, giới hạn truy cập admin, rate limiting, giám sát và kiểm tra bảo mật trước khi công bố.
