import argparse
from getpass import getpass

from sqlalchemy import select

from app.core.database import SessionLocal
from app.core.security import hash_password
from app.models.user import User, UserRole


def seed_admin(name: str, email: str, password: str) -> None:
    """Create the initial Admin user via CLI without exposing a public signup route."""
    normalized_email = email.strip().lower()
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")

    db = SessionLocal()
    try:
        existing = db.execute(select(User).where(User.email == normalized_email)).scalar_one_or_none()
        if existing is not None:
            print(f"User with email '{normalized_email}' already exists (role={existing.role.value}).")
            return

        admin_user = User(
            name=name.strip(),
            email=normalized_email,
            password_hash=hash_password(password),
            role=UserRole.ADMIN,
            is_active=True,
        )
        db.add(admin_user)
        db.commit()
        db.refresh(admin_user)
        print(f"Created initial Admin user: {admin_user.name} <{admin_user.email}> (id={admin_user.id})")
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create the first Admin user for PharmaCore MS.")
    parser.add_argument("--name", help="Admin full name")
    parser.add_argument("--email", help="Admin email address")
    parser.add_argument("--password", help="Admin password (min 8 chars; omit to enter securely)")
    args = parser.parse_args()

    name = args.name or input("Admin Full Name: ").strip()
    email = args.email or input("Admin Email: ").strip()
    password = args.password or getpass("Admin Password (min 8 chars): ")

    seed_admin(name=name, email=email, password=password)
