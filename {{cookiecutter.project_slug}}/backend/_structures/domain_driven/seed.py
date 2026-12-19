"""Demo data for local development. Safe to run repeatedly."""

from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.security import hash_password
from app.domains.users.models import User
from app.domains.users.repository import UserRepository

DEMO_USERNAME = "demo"
DEMO_PASSWORD = "demo-password"


async def seed_database(session: AsyncSession) -> None:
    users = UserRepository(session)
    if await users.get_by_username(DEMO_USERNAME) is None:
        users.add(
            User(
                username=DEMO_USERNAME,
                email=f"{DEMO_USERNAME}@example.com",
                full_name="Demo User",
                hashed_password=hash_password(DEMO_PASSWORD),
                is_verified=True,
            )
        )
        await session.commit()
