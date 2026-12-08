# TNUT-AI-Assistant

### Hệ thống trợ lý AI hỗ trợ tra cứu thông tin cho sinh viên Trường Đại học Kỹ thuật Công nghiệp Thái Nguyên (TNUT)

---

TNUT-AI-Assistant là hệ thống trợ lý ảo ứng dụng trí tuệ nhân tạo, được xây dựng nhằm hỗ trợ người dùng tra cứu thông tin và tìm kiếm nội dung từ nguồn dữ liệu của Trường Đại học Kỹ thuật Công nghiệp Thái Nguyên.

Hệ thống ứng dụng kiến trúc Retrieval-Augmented Generation (RAG), kết hợp mô hình embedding BGE-M3 và mô hình ngôn ngữ lớn (LLM), giúp truy xuất tài liệu liên quan và tạo câu trả lời dựa trên nguồn thông tin được quản lý trong hệ thống.

---

### Công nghệ sử dụng

- Backend: Python, FastAPI
- Frontend: React, TypeSript, Vite 5
- Database: PostgreSQL
- Vecto Database Extension: pgvector
- ORM: SQLAlchemy
- Database Migration: Alembic
- Embedding Model: BGE-M3
- LLM Integration: OpenAI-compatible API
- Authentication: JWT
- Frontend HTTP Client: Axios
- Version Control: Git, GitHub

Khi cài đặt cần chuẩn bị: Windows 11, Python 3.12, Node.js LTS, npm, PostgreSQL & pgvector, Docker, Visual Studio Code.

Lưu ý:

- Máy tính cần có đủ dung lượng lưu trữ cho các thư viện Python, Node.js và mô hình embedding BGE-M3.

- BGE-M3 được cấu hình chạy trên CPU, không bắt buộc phải có GPU NVIDIA.

- Cần có API Key hợp lệ từ nhà cung cấp mô hình ngôn ngữ lớn.

- Tài khoản PostgreSQL cần có quyền tạo extension vector để khởi tạo database.

---

### Tải xuống mã nguồn

Cách 1: Clone bằng Git

Mở CMD hoặc Terminal và thực hiện:

```git clone https://github.com/USERNAME/TNUT-AI-Assistant.git```

Di chuyển vào thư mục dự án:

```cd TNUT-AI-Assistant```

Thay USERNAME/TNUT-AI-Assistant bằng địa chỉ repository GitHub thực tế.

Cách 2: Tải file ZIP

Truy cập repository trên GitHub.

Chọn Code.

Chọn Download ZIP.

Giải nén vào thư mục mong muốn.

---

### Cài đặt Backend

#### 1. Mở thư mục Backend

Mở CMD và di chuyển đến thư mục Backend:

```cd /d "ĐƯỜNG_DẪN_DỰ_ÁN\backend"```

Ví dụ:

```cd /d "D:\TNUT-AI-Assistant\backend"```

#### 2. Tạo môi trường ảo Python

Tạo môi trường ảo:

```python -m venv .venv```

Kích hoạt môi trường:

```.venv\Scripts\activate```

Sau khi kích hoạt thành công, Terminal sẽ hiển thị tên môi trường .venv.
#### 3. Cài đặt thư viện Python

Nâng cấp pip:

```python -m pip install --upgrade pip```

Cài đặt các thư viện:

```pip install -r requirements.txt```

#### 4. Tạo file cấu hình môi trường Backend

Trong thư mục backend, tạo file có tên:

```.env```

File này không được cung cấp trong repository vì chứa thông tin xác thực và cấu hình riêng của từng môi trường.

Nội dung cấu hình cần có:

```
# PostgreSQL
DB_HOST=127.0.0.1
DB_PORT=5432
DB_NAME=tnut_ai_assistant
DB_USER=postgres
DB_PASSWORD=YOUR_DATABASE_PASSWORD

# JWT Authentication
JWT_SECRET_KEY=YOUR_RANDOM_SECRET_KEY

# LLM Provider
LLM_API_KEY=YOUR_LLM_API_KEY
LLM_MODEL=YOUR_MODEL_NAME

# Optional LLM Configuration
LLM_BASE_URL=
LLM_TEMPERATURE=0.2
LLM_JSON_MODE=true

# Embedding
EMBEDDING_WARMUP=true
```

#### 5. Khởi tạo cấu trúc database

Sau khi cấu hình PostgreSQL và Backend, thực hiện migration.

Đảm bảo đang ở thư mục backend và môi trường .venv đã được kích hoạt.

Chạy:

```alembic upgrade head```

Lệnh này sử dụng Alembic để thực thi các migration đã được cung cấp trong:

```backend/migrations/versions/```

Sau khi hoàn thành, database sẽ được tạo các bảng cần thiết cho hệ thống.

Có thể kiểm tra trong pgAdmin4 để xác nhận các bảng đã được khởi tạo.

#### 6. Tạo tài khoản quản trị viên

Dự án cung cấp script tạo tài khoản quản trị:

```python create_admin.py```

Hệ thống sẽ yêu cầu nhập:

- Tên đăng nhập.

- Mật khẩu.

- Xác nhận mật khẩu.

Yêu cầu đối với tài khoản:

- Tên đăng nhập từ 3 đến 50 ký tự.

- Mật khẩu tối thiểu 12 ký tự.

- Mật khẩu xác nhận phải trùng khớp.

Sau khi tạo thành công, tài khoản có quyền quản trị sẽ được lưu trong PostgreSQL.

#### 7. Khởi chạy Backend

Tiếp tục trong thư mục backend:

```python -m uvicorn main:app --host 127.0.0.1 --port 8000```

Nếu khởi chạy thành công, Backend sẽ hoạt động tại:

```http://127.0.0.1:8000```

Kiểm tra API:

```http://127.0.0.1:8000/```

Kiểm tra tài liệu API:

```http://127.0.0.1:8000/docs```

Kiểm tra kết nối database:

```http://127.0.0.1:8000/health/db```

API kiểm tra database trả về trạng thái kết nối và phiên bản pgvector khi kết nối thành công.

Lưu ý về mô hình embedding:

Backend sử dụng mô hình BAAI/bge-m3.

Ở lần chạy đầu tiên, hệ thống có thể cần tải mô hình từ Hugging Face. Vì vậy, cần có kết nối Internet và chờ quá trình tải, khởi tạo mô hình hoàn tất.

---

### Cài đặt Frontend

#### 1. Mở thư mục Frontend

Mở một cửa sổ CMD mới.

Di chuyển vào thư mục:

```cd /d "ĐƯỜNG_DẪN_DỰ_ÁN\frontend"```

#### 2. Cài đặt thư viện Node.js

Chạy:

```npm install```

npm sẽ tự động đọc package.json và package-lock.json để cài đặt các thư viện cần thiết.

Thư mục node_modules sẽ được tạo tự động sau khi cài đặt.

#### 3. Cấu hình kết nối Backend

Frontend có file cấu hình mẫu:

```frontend/.env.example```

Nội dung:

```VITE_API_BASE_URL=/api```

Đây là cấu hình mặc định của dự án.

Frontend sử dụng Vite Proxy để chuyển các request /api đến:

```http://127.0.0.1:8000```

Cấu hình proxy được khai báo trong:

```frontend/vite.config.ts```

Do đó, khi chạy Frontend và Backend trên cùng máy tính theo hướng dẫn này, không cần thay đổi cấu hình mặc định.

#### 4. Kiểm tra biên dịch Frontend

Trước khi khởi chạy, nên kiểm tra mã nguồn:

```npm run check```

Sau đó chạy build:

```npm run build```

Nếu hoàn tất mà không xuất hiện lỗi, Frontend đã vượt qua bước kiểm tra TypeScript và biên dịch Vite.

#### 5. Khởi chạy Frontend

Chạy:

```npm run dev```

Frontend sẽ hoạt động tại:

```http://localhost:5173```

---

### Chạy toàn bộ phần mềm

Sau khi hoàn tất cài đặt, cần duy trì hai cửa sổ Terminal hoạt động đồng thời.

#### Terminal 1: Backend

```cd /d "D:\TNUT-AI-Assistant\backend"```

```.venv\Scripts\activate```

```python -m uvicorn main:app --host 127.0.0.1 --port 8000```

#### Terminal 2: Frontend

```cd /d "D:\TNUT-AI-Assistant\frontend"```

```npm run dev```

Sau khi cả hai thành phần khởi chạy thành công, mở trình duyệt:

Giao diện người dùng:

```http://localhost:5173/chat``` 

Giao diện quản trị:

```http://localhost:5173/admin/login```

Hai cửa sổ Terminal cần được giữ hoạt động trong suốt quá trình sử dụng phần mềm.

Gợi ý: Có thể sử dụng file: ```start-tnut-ai-assistant.bat``` để khởi động toàn bộ phần mềm, thay vì mở từng terminal và gõ lệnh.

