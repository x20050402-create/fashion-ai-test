from sqlite3 import IntegrityError

from backend.auth import hash_password
from backend.database import create_user, default_expire_at, get_database_path, get_user_by_username, init_db


DEFAULT_USERS = [
    {
        "username": "admin",
        "password": "Admin@12345",
        "remaining_credits": 100,
        "plan": "admin-test",
        "is_admin": True,
    },
    {
        "username": "shop001",
        "password": "Shop@12345",
        "remaining_credits": 30,
        "plan": "trial",
        "is_admin": False,
    },
]


def main() -> None:
    init_db()
    print(f"数据库: {get_database_path()}")

    for account in DEFAULT_USERS:
        username = account["username"]
        existing_user = get_user_by_username(username)
        if existing_user is not None:
            print(f"已存在，跳过: {username}")
            continue

        try:
            create_user(
                username=username,
                password_hash=hash_password(account["password"]),
                remaining_credits=account["remaining_credits"],
                plan=account["plan"],
                expire_at=default_expire_at(days=30),
                status="active",
                is_admin=account["is_admin"],
            )
        except IntegrityError:
            print(f"已存在，跳过: {username}")
        else:
            print(f"已创建: {username} / {account['password']}")


if __name__ == "__main__":
    main()
