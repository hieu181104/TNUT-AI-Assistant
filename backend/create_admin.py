from getpass import getpass

from pwdlib import PasswordHash
from sqlalchemy import select

from db_session import SessionLocal
from models.entities import User


password_hasher = PasswordHash.recommended()


def main():
    print("=== TAO TAI KHOAN QUAN TRI TNUT ===")

    username = input("Ten dang nhap: ").strip()

    if not 3 <= len(username) <= 50:
        print("Ten dang nhap phai co 3-50 ky tu.")
        return

    password = getpass("Mat khau: ")

    if len(password) < 12:
        print("Mat khau phai co it nhat 12 ky tu.")
        return

    confirm = getpass("Nhap lai mat khau: ")

    if password != confirm:
        print("Hai mat khau khong khop.")
        return

    with SessionLocal.begin() as db:
        existing_user = db.scalar(
            select(User).where(User.username == username)
        )

        if existing_user is not None:
            print("Ten dang nhap da ton tai.")
            return

        admin = User(
            username=username,
            password_hash=password_hasher.hash(password),
            role="admin",
            is_active=True,
        )

        db.add(admin)

    print("Da tao tai khoan quan tri thanh cong!")


if __name__ == "__main__":
    main()
