# base là lớp cơ sở dùng chung cho tất cả SQLAlchemy Models. Các bảng sẽ kế thừa từ lớp này.

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass

