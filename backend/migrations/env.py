import sys
from pathlib import Path
from logging.config import fileConfig

from alembic import context

# Them thu muc backend vao Python path
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from database import engine
from models.base import Base
import models

# Cau hinh Alembic
config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Metadata cua cac SQLAlchemy Models
target_metadata = Base.metadata


def run_migrations_offline():
    """Chay migration khong can ket noi truc tiep."""

    url = engine.url.render_as_string(
        hide_password=False
    )

    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    """Chay migration voi ket noi PostgreSQL."""

    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

# Đoạn mã này thực hiện:
# Sử dụng engine từ database.py để kết nối PostgreSQL.
# Sử dụng Base.metadata để nhận diện những bảng được khai báo trong Models.
# Cho phép Alembic so sánh cấu trúc bảng trong mã Python với cơ sở dữ liệu.
# Quản lý việc thực thi các migration.
# Sau khi lưu file, không cần điền mật khẩu PostgreSQL trực tiếp vào alembic.ini.